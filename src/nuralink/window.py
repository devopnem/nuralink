"""Main NuraLink Adw.ApplicationWindow with NavigationSplitView and 8 views."""

from __future__ import annotations

import threading
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from nuralink import APP_NAME
from nuralink.ui.calls_view import CallsView
from nuralink.ui.console_view import ConsoleView
from nuralink.ui.contacts_view import ContactsView
from nuralink.ui.dashboard_view import DashboardView
from nuralink.ui.dialogs import PreferencesDialog
from nuralink.ui.screenshots_view import ScreenshotsView
from nuralink.ui.sms_view import SmsView
from nuralink.ui.sync_view import SyncView
from nuralink.ui.system_view import SystemView


NAV_ITEMS = (
    ("dashboard", "Dashboard", "utilities-system-monitor-symbolic"),
    ("screenshots", "Screenshots", "camera-photo-symbolic"),
    ("sync", "Folder Sync", "emblem-synchronizing-symbolic"),
    ("contacts", "Contacts", "x-office-address-book-symbolic"),
    ("calls", "Call Log", "call-start-symbolic"),
    ("sms", "SMS Messages", "mail-unread-symbolic"),
    ("system", "System Control", "preferences-system-symbolic"),
    ("console", "Console & Macros", "utilities-terminal-symbolic"),
)


class NuraLinkWindow(Adw.ApplicationWindow):
    """Primary desktop window hosting the sidebar, live connection status, and 8 views."""

    def __init__(self, application: Any) -> None:
        super().__init__(application=application, title=APP_NAME, default_width=1160, default_height=760)
        self.app = application
        self.config_mgr = application.config_mgr
        self.ssh = application.ssh
        self.bridge = application.bridge
        self.rsync = application.rsync
        self.is_connected = False
        self._suppress_profile_change = False

        self.toast_overlay = Adw.ToastOverlay()
        self.split_view = Adw.NavigationSplitView(min_sidebar_width=240, max_sidebar_width=300)

        # ---- Sidebar ----
        sidebar_toolbar = Adw.ToolbarView()
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle="Nura Companion"))

        menu = Gio.Menu()
        menu.append("Preferences", "app.preferences")
        menu.append("About NuraLink", "app.about")
        menu.append("Quit", "app.quit")
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Main Menu")
        sidebar_header.pack_end(menu_btn)
        sidebar_toolbar.add_top_bar(sidebar_header)

        sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=6, margin_bottom=10, margin_start=10, margin_end=10)

        # Profile selector
        self.profile_dd = Gtk.DropDown()
        self.profile_dd.connect("notify::selected", self._on_profile_selected)
        sidebar_box.append(self.profile_dd)

        # Live connection status card
        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=2, margin_bottom=4, margin_start=4, margin_end=4)
        self.status_dot = Gtk.Box()
        self.status_dot.add_css_class("status-dot")
        self.status_dot.add_css_class("status-checking")
        self.status_dot.set_valign(Gtk.Align.CENTER)

        self.status_label = Gtk.Label(label="Checking SSH…", xalign=0, hexpand=True, ellipsize=3)
        self.status_label.add_css_class("caption")

        reconn_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Check Connection")
        reconn_btn.add_css_class("flat")
        reconn_btn.connect("clicked", lambda *_: self.check_connection(trigger_refresh=True))

        status_row.append(self.status_dot)
        status_row.append(self.status_label)
        status_row.append(reconn_btn)
        sidebar_box.append(status_row)

        # Setup SSH Key helper button (shown prominently when auth fails)
        self.setup_key_btn = Gtk.Button(label="Setup SSH Key (ssh-copy-id)", visible=False)
        self.setup_key_btn.add_css_class("suggested-action")
        self.setup_key_btn.connect("clicked", lambda *_: self.launch_ssh_key_setup())
        sidebar_box.append(self.setup_key_btn)

        # Navigation list
        self.nav_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, vexpand=True)
        self.nav_list.add_css_class("navigation-sidebar")
        self._nav_rows: dict[str, Gtk.ListBoxRow] = {}
        for key, label, icon in NAV_ITEMS:
            row = Gtk.ListBoxRow()
            row._nav_key = key  # type: ignore[attr-defined]
            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
            hb.append(Gtk.Image.new_from_icon_name(icon))
            hb.append(Gtk.Label(label=label, xalign=0))
            row.set_child(hb)
            self.nav_list.append(row)
            self._nav_rows[key] = row
        self.nav_list.connect("row-selected", self._on_nav_selected)

        nav_scroll = Gtk.ScrolledWindow(vexpand=True)
        nav_scroll.set_child(self.nav_list)
        sidebar_box.append(nav_scroll)

        # Quick App Font Size Control
        font_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, margin_top=4)
        font_lbl = Gtk.Label(label="Text Size", xalign=0, hexpand=True)
        font_lbl.add_css_class("dim-label")
        font_lbl.add_css_class("caption")

        dec_btn = Gtk.Button(label="A-", tooltip_text="Decrease Font Size (Ctrl+-)")
        dec_btn.add_css_class("flat")
        dec_btn.connect("clicked", lambda *_: self.app.adjust_font_scale(-10))

        self.font_scale_btn = Gtk.Button(
            label=f"{self.config_mgr.config.ui_font_scale}%",
            tooltip_text="Reset Font Size to 100% (Ctrl+0)",
        )
        self.font_scale_btn.add_css_class("flat")
        self.font_scale_btn.connect("clicked", lambda *_: self.app.set_font_scale(100))

        inc_btn = Gtk.Button(label="A+", tooltip_text="Increase Font Size (Ctrl++)")
        inc_btn.add_css_class("flat")
        inc_btn.connect("clicked", lambda *_: self.app.adjust_font_scale(10))

        for w in (font_lbl, dec_btn, self.font_scale_btn, inc_btn):
            font_bar.append(w)
        sidebar_box.append(font_bar)

        sidebar_toolbar.set_content(sidebar_box)
        sidebar_page = Adw.NavigationPage.new(sidebar_toolbar, APP_NAME)
        self.split_view.set_sidebar(sidebar_page)

        # ---- Content Area ----
        content_toolbar = Adw.ToolbarView()
        self.content_header = Adw.HeaderBar()
        self.content_title = Adw.WindowTitle(title="Dashboard", subtitle=self.ssh.profile.target)
        self.content_header.set_title_widget(self.content_title)
        content_toolbar.add_top_bar(self.content_header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True, hexpand=True)
        self.dashboard_view = DashboardView(self)
        self.screenshots_view = ScreenshotsView(self)
        self.sync_view = SyncView(self)
        self.contacts_view = ContactsView(self)
        self.calls_view = CallsView(self)
        self.sms_view = SmsView(self)
        self.system_view = SystemView(self)
        self.console_view = ConsoleView(self)

        self._views: dict[str, Gtk.Widget] = {
            "dashboard": self.dashboard_view,
            "screenshots": self.screenshots_view,
            "sync": self.sync_view,
            "contacts": self.contacts_view,
            "calls": self.calls_view,
            "sms": self.sms_view,
            "system": self.system_view,
            "console": self.console_view,
        }
        for key, widget in self._views.items():
            self.stack.add_named(widget, key)

        content_toolbar.set_content(self.stack)
        content_page = Adw.NavigationPage.new(content_toolbar, "Dashboard")
        self.split_view.set_content(content_page)

        self.toast_overlay.set_child(self.split_view)
        self.set_content(self.toast_overlay)

        self._reload_profile_dropdown()
        self.nav_list.select_row(self._nav_rows["dashboard"])

        # Initial connection check + periodic auto-reconnect monitor every 15s
        self.check_connection(trigger_refresh=True)
        GLib.timeout_add_seconds(15, self._periodic_connection_check)

    # ------------------------------------------------------------------
    # Profiles & Connection Monitoring
    # ------------------------------------------------------------------

    def _reload_profile_dropdown(self) -> None:
        self._suppress_profile_change = True
        try:
            profiles = self.config_mgr.config.profiles
            labels = [f"{p.name} ({p.host})" for p in profiles]
            self.profile_dd.set_model(Gtk.StringList.new(labels))
            active_id = self.config_mgr.config.active_profile_id
            for idx, p in enumerate(profiles):
                if p.id == active_id:
                    self.profile_dd.set_selected(idx)
                    break
        finally:
            self._suppress_profile_change = False

    def _on_profile_selected(self, dd: Gtk.DropDown, _pspec) -> None:
        if self._suppress_profile_change:
            return
        idx = dd.get_selected()
        profiles = self.config_mgr.config.profiles
        if 0 <= idx < len(profiles):
            prof = profiles[idx]
            self.config_mgr.config.active_profile_id = prof.id
            self.config_mgr.save()
            self.ssh.set_profile(prof)
            self.rsync.set_profile(prof)
            self.bridge.invalidate_deploy_cache()
            self.content_title.set_subtitle(prof.target)
            self.check_connection(trigger_refresh=True)

    def _periodic_connection_check(self) -> bool:
        self.check_connection(trigger_refresh=False)
        return True

    def check_connection(self, *, trigger_refresh: bool = False) -> None:
        self._set_status_dot("status-checking")
        self.status_label.set_text(f"Connecting to {self.ssh.profile.host}…")

        def _worker() -> None:
            ok, latency_ms, err = self.ssh.check_connection()
            auth_fail = (not ok) and self.ssh.is_auth_error(err)
            GLib.idle_add(self._apply_connection_status, ok, latency_ms, err, auth_fail, trigger_refresh)

        threading.Thread(target=_worker, daemon=True).start()

    def _set_status_dot(self, css_class: str) -> None:
        for cls in ("status-online", "status-offline", "status-checking"):
            self.status_dot.remove_css_class(cls)
        self.status_dot.add_css_class(css_class)

    def _apply_connection_status(
        self,
        ok: bool,
        latency_ms: float,
        err: str,
        auth_fail: bool,
        trigger_refresh: bool,
    ) -> None:
        was_connected = self.is_connected
        self.is_connected = ok
        if ok:
            self._set_status_dot("status-online")
            self.status_label.set_text(f"Connected · {latency_ms:.0f} ms")
            self.setup_key_btn.set_visible(False)
            if trigger_refresh or not was_connected:
                self._refresh_active_view()
        else:
            self._set_status_dot("status-offline")
            short_err = "Auth required" if auth_fail else "Offline"
            self.status_label.set_text(f"{short_err} ({self.ssh.profile.host})")
            self.setup_key_btn.set_visible(auth_fail)
            if trigger_refresh and err:
                self.show_toast(f"SSH connection failed: {err.splitlines()[0]}")

    def launch_ssh_key_setup(self) -> None:
        ok, err = self.ssh.open_external_terminal(
            preferred_terminal=self.config_mgr.config.preferred_terminal,
            run_copy_id=True,
        )
        if ok:
            self.show_toast("Opened terminal for ssh-copy-id. Refresh after completing.")
        else:
            self.show_toast(err)

    # ------------------------------------------------------------------
    # Navigation & Cross-View Actions
    # ------------------------------------------------------------------

    def _on_nav_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        key = row._nav_key  # type: ignore[attr-defined]
        self.stack.set_visible_child_name(key)
        for k, label, _icon in NAV_ITEMS:
            if k == key:
                self.content_title.set_title(label)
                break
        if self.is_connected:
            self._refresh_active_view()

    def _refresh_active_view(self) -> None:
        name = self.stack.get_visible_child_name()
        view = self._views.get(name or "")
        if view is not None and hasattr(view, "refresh"):
            view.refresh()

    def open_sms_for_number(self, number: str) -> None:
        self.nav_list.select_row(self._nav_rows["sms"])
        self.sms_view.focus_number(number)

    def open_new_contact_with_number(self, number: str) -> None:
        self.nav_list.select_row(self._nav_rows["contacts"])
        self.contacts_view.open_editor(None, prefill_number=number)

    def open_preferences(self) -> None:
        def _on_changed() -> None:
            self._reload_profile_dropdown()
            self.dashboard_view.reschedule_timer()
            self.app.apply_font_scale(self.config_mgr.config.ui_font_scale)

        dlg = PreferencesDialog(
            self.config_mgr,
            on_changed=_on_changed,
            on_setup_ssh_key=self.launch_ssh_key_setup,
        )
        dlg.present(self)

    def show_toast(self, message: str, timeout: int = 3) -> None:
        self.toast_overlay.add_toast(Adw.Toast(title=message, timeout=timeout))

    def update_font_scale_label(self, scale_pct: int) -> None:
        if hasattr(self, "font_scale_btn"):
            self.font_scale_btn.set_label(f"{scale_pct}%")
