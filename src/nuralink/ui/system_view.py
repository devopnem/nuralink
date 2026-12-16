"""View 7: Whole-System Control Center (Hardware/Radios, Services, Logs, Packages & Power)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from nuralink.core.models import ServiceUnit
from nuralink.ui.dialogs import show_confirm_dialog, show_sudo_password_dialog


PINNED_SERVICES = (
    "phosh.service",
    "ModemManager.service",
    "NetworkManager.service",
    "sshd.service",
    "bluetooth.service",
    "pipewire.service",
    "pulseaudio.service",
)


class SystemView(Gtk.Box):
    """Tabbed Libadwaita control center for radios, services, logs, apk packages, and power."""

    def __init__(self, window: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self._suppress_signals = False
        self._service_scope = "system"
        self._all_units: list[ServiceUnit] = []
        self._service_rows: list[Gtk.Widget] = []
        self._bright_debounce_id: int | None = None
        self._vol_debounce_id: int | None = None
        self._upgrade_checks: list[tuple[str, Gtk.CheckButton]] = []
        self._apk_cancel_event: threading.Event | None = None

        self.stack = Adw.ViewStack(vexpand=True, hexpand=True)
        switcher = Adw.ViewSwitcherBar(stack=self.stack, reveal=True)

        top_switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE, halign=Gtk.Align.CENTER, margin_top=10, margin_bottom=6)
        self.append(top_switcher)

        self.stack.add_titled_with_icon(self._build_hardware_tab(), "hardware", "Hardware", "preferences-system-symbolic")
        self.stack.add_titled_with_icon(self._build_services_tab(), "services", "Services", "system-run-symbolic")
        self.stack.add_titled_with_icon(self._build_logs_tab(), "logs", "Logs", "utilities-system-monitor-symbolic")
        self.stack.add_titled_with_icon(self._build_packages_power_tab(), "pkg_power", "Packages & Power", "system-software-install-symbolic")

        self.append(self.stack)
        self.append(switcher)
        switcher.set_visible(False)

    # ------------------------------------------------------------------
    # Tab 1: Hardware & Radio Toggles
    # ------------------------------------------------------------------

    def _build_hardware_tab(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=820, margin_top=14, margin_bottom=24, margin_start=18, margin_end=18)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label="Radios, Display & Audio", xalign=0, hexpand=True)
        lbl.add_css_class("title-3")
        ref_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh Hardware State")
        ref_btn.connect("clicked", lambda *_: self.refresh_hardware())
        hdr.append(lbl)
        hdr.append(ref_btn)
        box.append(hdr)

        radios = Adw.PreferencesGroup(title="Wireless & Flashlight")
        self.wifi_row = Adw.SwitchRow(title="Wi-Fi", subtitle="NetworkManager wifi radio (nmcli)")
        self.bt_row = Adw.SwitchRow(title="Bluetooth", subtitle="BlueZ / rfkill bluetooth")
        self.nfc_row = Adw.SwitchRow(title="NFC", subtitle="rfkill nfc")
        self.wwan_row = Adw.SwitchRow(title="Mobile Data", subtitle="NetworkManager wwan radio")
        self.torch_row = Adw.SwitchRow(title="Flashlight / Torch", subtitle="Auto-detected LED under /sys/class/leds")

        for ctrl, row in (
            ("wifi", self.wifi_row),
            ("bluetooth", self.bt_row),
            ("nfc", self.nfc_row),
            ("mobile_data", self.wwan_row),
            ("torch", self.torch_row),
        ):
            row.connect("notify::active", self._on_switch_control, ctrl)
            radios.add(row)
        box.append(radios)

        sliders = Adw.PreferencesGroup(title="Screen Brightness & Audio Volume")

        bright_row = Adw.ActionRow(title="Screen Brightness")
        self.bright_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 100, 1)
        self.bright_scale.set_size_request(240, -1)
        self.bright_scale.set_draw_value(True)
        self.bright_scale.connect("value-changed", self._on_brightness_changed)
        bright_row.add_suffix(self.bright_scale)
        sliders.add(bright_row)

        vol_row = Adw.ActionRow(title="Audio Volume")
        self.vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.vol_scale.set_size_request(240, -1)
        self.vol_scale.set_draw_value(True)
        self.vol_scale.connect("value-changed", self._on_volume_changed)
        vol_row.add_suffix(self.vol_scale)
        sliders.add(vol_row)

        self.mute_row = Adw.SwitchRow(title="Mute Audio", subtitle="PipeWire / PulseAudio default sink")
        self.mute_row.connect("notify::active", self._on_switch_control, "mute")
        sliders.add(self.mute_row)
        box.append(sliders)

        clamp.set_child(box)
        scroll.set_child(clamp)
        return scroll

    def refresh(self) -> None:
        self.refresh_hardware()
        self.refresh_services()

    def refresh_hardware(self) -> None:
        def _worker() -> None:
            try:
                st = self.window.bridge.get_system_status()
                GLib.idle_add(self._apply_hardware, st)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Hardware status error: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_hardware(self, st: dict[str, Any]) -> None:
        self._suppress_signals = True
        try:
            for key, row in (
                ("wifi", self.wifi_row),
                ("bluetooth", self.bt_row),
                ("nfc", self.nfc_row),
                ("mobile_data", self.wwan_row),
                ("torch", self.torch_row),
                ("muted", self.mute_row),
            ):
                val = st.get(key)
                row.set_sensitive(val is not None)
                if val is not None:
                    row.set_active(bool(val))
            if st.get("brightness") is not None:
                self.bright_scale.set_value(float(st["brightness"]))
            if st.get("volume") is not None:
                self.vol_scale.set_value(min(100.0, float(st["volume"])))
        finally:
            self._suppress_signals = False

    def _needs_sudo(self, msg: str) -> bool:
        low = (msg or "").lower()
        return any(k in low for k in ("needs_sudo", "not authorized", "permission denied", "not permitted"))

    def _on_switch_control(self, row: Adw.SwitchRow, _pspec, control: str) -> None:
        if self._suppress_signals:
            return
        val = row.get_active()

        def _worker() -> None:
            try:
                self.window.bridge.set_system_control(control, val)
                GLib.idle_add(self.refresh_hardware)
            except Exception as exc:
                msg = str(exc)
                if self._needs_sudo(msg):
                    GLib.idle_add(self._prompt_sudo_control, control, val, row)
                else:
                    GLib.idle_add(self._revert_switch, row, not val, f"{control} toggle failed: {msg}")

        threading.Thread(target=_worker, daemon=True).start()

    def _prompt_sudo_control(self, control: str, val: Any, row: Adw.SwitchRow | None) -> None:
        if row is not None:
            self._revert_switch(row, not bool(val), "")

        def _with_pw(pwd: str) -> None:
            def _worker() -> None:
                try:
                    self.window.bridge.set_system_control_sudo(control, val, pwd)
                    GLib.idle_add(self.refresh_hardware)
                    GLib.idle_add(self.window.show_toast, f"Updated {control} via sudo.")
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"sudo {control} failed: {exc}")
                    GLib.idle_add(self.refresh_hardware)

            threading.Thread(target=_worker, daemon=True).start()

        show_sudo_password_dialog(self.window, f"Change {control} -> {val}", _with_pw)

    def _revert_switch(self, row: Adw.SwitchRow, previous_val: bool, msg: str) -> None:
        self._suppress_signals = True
        try:
            row.set_active(previous_val)
        finally:
            self._suppress_signals = False
        if msg:
            self.window.show_toast(msg)

    def _on_brightness_changed(self, scale: Gtk.Scale) -> None:
        if self._suppress_signals:
            return
        if self._bright_debounce_id is not None:
            GLib.source_remove(self._bright_debounce_id)
        val = int(scale.get_value())

        def _fire() -> bool:
            self._bright_debounce_id = None
            threading.Thread(target=lambda: self._safe_set_control("brightness", val), daemon=True).start()
            return False

        self._bright_debounce_id = GLib.timeout_add(250, _fire)

    def _on_volume_changed(self, scale: Gtk.Scale) -> None:
        if self._suppress_signals:
            return
        if self._vol_debounce_id is not None:
            GLib.source_remove(self._vol_debounce_id)
        val = int(scale.get_value())

        def _fire() -> bool:
            self._vol_debounce_id = None
            threading.Thread(target=lambda: self._safe_set_control("volume", val), daemon=True).start()
            return False

        self._vol_debounce_id = GLib.timeout_add(200, _fire)

    def _safe_set_control(self, ctrl: str, val: Any) -> None:
        try:
            self.window.bridge.set_system_control(ctrl, val)
        except Exception as exc:
            msg = str(exc)
            if ctrl == "brightness" and self._needs_sudo(msg):
                GLib.idle_add(self._prompt_sudo_control, ctrl, val, None)
            else:
                GLib.idle_add(self.window.show_toast, f"Failed to set {ctrl}: {msg}")

    # ------------------------------------------------------------------
    # Tab 2: Services Manager
    # ------------------------------------------------------------------

    def _build_services_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=14, margin_start=16, margin_end=16)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.svc_search = Gtk.SearchEntry(placeholder_text="Filter systemd units...", hexpand=True)
        self.svc_search.connect("search-changed", lambda *_: self._render_services())

        scope_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        scope_box.add_css_class("linked")
        sys_btn = Gtk.ToggleButton(label="System", active=True)
        usr_btn = Gtk.ToggleButton(label="User (--user)", group=sys_btn)
        sys_btn.connect("toggled", self._on_scope_toggled, "system")
        usr_btn.connect("toggled", self._on_scope_toggled, "user")
        scope_box.append(sys_btn)
        scope_box.append(usr_btn)

        ref_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh Services")
        ref_btn.connect("clicked", lambda *_: self.refresh_services())

        for w in (self.svc_search, scope_box, ref_btn):
            bar.append(w)
        box.append(bar)

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.svc_group = Adw.PreferencesGroup(title="Pinned & Active Units")
        clamp = Adw.Clamp(maximum_size=900)
        clamp.set_child(self.svc_group)
        scroll.set_child(clamp)
        box.append(scroll)
        return box

    def _on_scope_toggled(self, btn: Gtk.ToggleButton, scope: str) -> None:
        if btn.get_active():
            self._service_scope = scope
            self.refresh_services()

    def refresh_services(self) -> None:
        scope = self._service_scope

        def _worker() -> None:
            try:
                units = self.window.bridge.list_services(scope=scope)
                GLib.idle_add(self._set_services, units)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Services error: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _set_services(self, units: list[ServiceUnit]) -> None:
        self._all_units = units
        self._render_services()

    def _render_services(self) -> None:
        for w in self._service_rows:
            self.svc_group.remove(w)
        self._service_rows.clear()

        q = self.svc_search.get_text().strip().lower()
        pinned_set = set(PINNED_SERVICES)
        sorted_units = sorted(
            self._all_units,
            key=lambda u: (0 if u.unit in pinned_set else 1, u.unit.lower()),
        )
        shown = 0
        for u in sorted_units:
            if q and q not in f"{u.unit} {u.description} {u.active}".lower():
                continue
            pin_badge = "★ " if u.unit in pinned_set else ""
            row = Adw.ActionRow(
                title=f"{pin_badge}{u.unit}",
                subtitle=f"{u.active} ({u.sub}) — {u.description}",
            )
            for act, icon, tip in (
                ("start", "media-playback-start-symbolic", "Start"),
                ("stop", "media-playback-stop-symbolic", "Stop"),
                ("restart", "view-refresh-symbolic", "Restart"),
                ("status", "dialog-information-symbolic", "View Status"),
            ):
                b = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=tip)
                b.add_css_class("flat")
                b.connect("clicked", lambda _btn, unit=u, a=act: self._run_service_action(unit, a))
                row.add_suffix(b)

            self.svc_group.add(row)
            self._service_rows.append(row)
            shown += 1
            if shown >= 80:
                break

    def _run_service_action(self, unit: ServiceUnit, action: str) -> None:
        def _execute(sudo_pw: str | None) -> None:
            def _worker() -> None:
                try:
                    res = self.window.bridge.service_action(unit.unit, action, scope=unit.scope, sudo_password=sudo_pw)
                    if action == "status":
                        GLib.idle_add(self._show_text_dialog, f"Status: {unit.unit}", res.get("output", ""))
                    else:
                        GLib.idle_add(self.window.show_toast, f"{action.title()}ed {unit.unit}")
                        GLib.idle_add(self.refresh_services)
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"Service action failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        if unit.scope == "system" and action != "status":
            show_sudo_password_dialog(self.window, f"systemctl {action} {unit.unit}", _execute)
        else:
            _execute(None)

    def _show_text_dialog(self, title: str, text: str) -> None:
        dlg = Adw.Dialog(title=title, content_width=640, content_height=420)
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        scroll = Gtk.ScrolledWindow(vexpand=True)
        view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.NONE, left_margin=12, right_margin=12, top_margin=10, bottom_margin=10)
        view.add_css_class("monospace-log")
        view.get_buffer().set_text(text)
        scroll.set_child(view)
        tv.set_content(scroll)
        dlg.set_child(tv)
        dlg.present(self.window)

    # ------------------------------------------------------------------
    # Tab 3: Logs Viewer (journalctl & dmesg)
    # ------------------------------------------------------------------

    def _build_logs_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=14, margin_start=16, margin_end=16)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.log_source_dd = Gtk.DropDown.new_from_strings(["journalctl", "dmesg"])
        self.log_unit_entry = Gtk.Entry(placeholder_text="Unit (optional, e.g. phosh)")
        self.log_prio_dd = Gtk.DropDown.new_from_strings(["All priorities", "err", "warning", "info", "debug"])
        self.log_lines_spin = Gtk.SpinButton.new_with_range(50, 2000, 50)
        self.log_lines_spin.set_value(200)

        fetch_btn = Gtk.Button(label="Fetch Logs")
        fetch_btn.add_css_class("suggested-action")
        fetch_btn.connect("clicked", self._on_fetch_logs)

        save_btn = Gtk.Button(label="Save to File")
        save_btn.connect("clicked", self._on_save_logs)

        for w in (self.log_source_dd, self.log_unit_entry, self.log_prio_dd, self.log_lines_spin, fetch_btn, save_btn):
            bar.append(w)
        box.append(bar)

        self.log_filter = Gtk.SearchEntry(placeholder_text="Filter fetched log lines...")
        self.log_filter.connect("search-changed", self._on_filter_logs)
        box.append(self.log_filter)

        self._raw_log_text = ""
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scroll.add_css_class("card")
        self.log_view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.NONE, left_margin=10, right_margin=10, top_margin=8, bottom_margin=8)
        self.log_view.add_css_class("monospace-log")
        scroll.set_child(self.log_view)
        box.append(scroll)
        return box

    def _on_fetch_logs(self, *_args) -> None:
        is_dmesg = self.log_source_dd.get_selected() == 1
        unit = self.log_unit_entry.get_text().strip()
        prios = ["", "err", "warning", "info", "debug"]
        prio = prios[self.log_prio_dd.get_selected()]
        lines = int(self.log_lines_spin.get_value())

        def _worker() -> None:
            try:
                if is_dmesg:
                    txt = self.window.bridge.get_dmesg_logs(lines=lines, priority=prio)
                else:
                    txt = self.window.bridge.get_journal_logs(unit=unit, priority=prio, lines=lines)
                GLib.idle_add(self._set_log_text, txt)
            except Exception as exc:
                msg = str(exc)
                if is_dmesg and ("DMESG_NEEDS_SUDO" in msg or "not permitted" in msg.lower() or "permission denied" in msg.lower()):
                    GLib.idle_add(self._prompt_sudo_dmesg, lines, prio)
                else:
                    GLib.idle_add(self.window.show_toast, f"Logs error: {msg}")

        threading.Thread(target=_worker, daemon=True).start()


    def _prompt_sudo_dmesg(self, lines: int, prio: str) -> None:
        def _with_pw(pwd: str) -> None:
            def _worker() -> None:
                try:
                    txt = self.window.bridge.get_dmesg_logs_sudo(pwd, lines=lines, priority=prio)
                    GLib.idle_add(self._set_log_text, txt)
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"sudo dmesg error: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        show_sudo_password_dialog(self.window, f"dmesg -T (last {lines} lines)", _with_pw)

    def _set_log_text(self, text: str) -> None:
        self._raw_log_text = text
        self._on_filter_logs()

    def _on_filter_logs(self, *_args) -> None:
        q = self.log_filter.get_text().strip().lower()
        if not q:
            filtered = self._raw_log_text
        else:
            filtered = "\n".join(ln for ln in self._raw_log_text.splitlines() if q in ln.lower())
        self.log_view.get_buffer().set_text(filtered)

    def _on_save_logs(self, *_args) -> None:
        buf = self.log_view.get_buffer()
        content = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        if not content.strip():
            self.window.show_toast("No log output to save.")
            return
        dlg = Gtk.FileDialog(title="Save Log to File", initial_name="nura-system.log")

        def _chosen(_d, res) -> None:
            try:
                gfile = dlg.save_finish(res)
            except Exception:
                return
            try:
                Path(gfile.get_path()).write_text(content, encoding="utf-8")
                self.window.show_toast(f"Saved log to {Path(gfile.get_path()).name}")
            except OSError as exc:
                self.window.show_toast(f"Save failed: {exc}")

        dlg.save(self.window, None, _chosen)

    # ------------------------------------------------------------------
    # Tab 4: Packages (apk) & Power Tools
    # ------------------------------------------------------------------

    def _build_packages_power_tab(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=860, margin_top=14, margin_bottom=24, margin_start=18, margin_end=18)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)

        # APK group
        apk_group = Adw.PreferencesGroup(title="Alpine / postmarketOS Packages (apk)")
        upg_row = Adw.ActionRow(title="Check & Install Upgrades", subtitle="Refresh package index (`apk update`) or check upgradable packages")
        sync_idx_btn = Gtk.Button(label="Refresh Index", valign=Gtk.Align.CENTER, tooltip_text="Run sudo apk update")
        sync_idx_btn.connect("clicked", self._on_apk_update_index)
        upg_btn = Gtk.Button(label="Check", valign=Gtk.Align.CENTER)
        upg_btn.connect("clicked", self._on_check_upgrades)
        upg_row.add_suffix(sync_idx_btn)
        upg_row.add_suffix(upg_btn)
        apk_group.add(upg_row)

        self.apk_laptop_net_row = Adw.SwitchRow(
            title="Use Laptop Internet (Direct Proxy)",
            subtitle="Serves an ephemeral local HTTP/HTTPS proxy on the USB/LAN link so apk works when the phone is offline",
            active=True,
        )
        apk_group.add(self.apk_laptop_net_row)

        inst_row = Adw.ActionRow(title="Install Local .apk Package", subtitle="Uploads a .apk from Void Linux to /tmp and runs `apk add --allow-untrusted` via sudo")
        inst_btn = Gtk.Button(label="Pick .apk…", valign=Gtk.Align.CENTER)
        inst_btn.connect("clicked", self._on_install_local_apk)
        inst_row.add_suffix(inst_btn)
        apk_group.add(inst_row)

        search_row = Adw.EntryRow(title="Inspect Installed Packages (filter)")
        search_btn = Gtk.Button(label="Search", valign=Gtk.Align.CENTER)
        search_btn.connect("clicked", lambda *_: self._on_search_apk(search_row.get_text()))
        search_row.add_suffix(search_btn)
        search_row.connect("entry-activated", lambda *_: self._on_search_apk(search_row.get_text()))
        apk_group.add(search_row)
        box.append(apk_group)

        # Interactive Upgrades Selection Box (revealed when upgrades exist)
        self.upgrades_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        upg_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.upgrades_count_lbl = Gtk.Label(label="0 upgrades available", xalign=0, hexpand=True)
        self.upgrades_count_lbl.add_css_class("heading")

        sel_all_btn = Gtk.Button(label="Select All")
        sel_all_btn.add_css_class("flat")
        sel_all_btn.connect("clicked", lambda *_: self._set_all_upgrades_checked(True))

        sel_none_btn = Gtk.Button(label="None")
        sel_none_btn.add_css_class("flat")
        sel_none_btn.connect("clicked", lambda *_: self._set_all_upgrades_checked(False))

        self.install_sel_btn = Gtk.Button(label="Install Selected")
        self.install_sel_btn.connect("clicked", self._on_install_selected_upgrades)

        self.install_all_btn = Gtk.Button(label="Install All")
        self.install_all_btn.add_css_class("suggested-action")
        self.install_all_btn.connect("clicked", self._on_install_all_upgrades)

        for w in (self.upgrades_count_lbl, sel_all_btn, sel_none_btn, self.install_sel_btn, self.install_all_btn):
            upg_bar.append(w)
        self.upgrades_panel.append(upg_bar)

        upg_scroll = Gtk.ScrolledWindow(min_content_height=160, max_content_height=240)
        upg_scroll.add_css_class("card")
        self.upgrades_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=8, margin_bottom=8, margin_start=10, margin_end=10)
        upg_scroll.set_child(self.upgrades_list_box)
        self.upgrades_panel.append(upg_scroll)
        box.append(self.upgrades_panel)

        apk_status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.apk_spinner = Gtk.Spinner()
        self.apk_status_lbl = Gtk.Label(label="Ready", xalign=0, hexpand=True)
        self.apk_status_lbl.add_css_class("dim-label")
        self.apk_stop_btn = Gtk.Button(label="Stop", visible=False)
        self.apk_stop_btn.add_css_class("destructive-action")
        self.apk_stop_btn.connect("clicked", self._on_apk_stop)
        apk_status_bar.append(self.apk_spinner)
        apk_status_bar.append(self.apk_status_lbl)
        apk_status_bar.append(self.apk_stop_btn)
        box.append(apk_status_bar)

        self.apk_scroll = Gtk.ScrolledWindow(min_content_height=180)
        self.apk_scroll.add_css_class("card")
        self.apk_output = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=10, right_margin=10, top_margin=8, bottom_margin=8)
        self.apk_output.add_css_class("monospace-log")
        self.apk_scroll.set_child(self.apk_output)
        box.append(self.apk_scroll)

        # Power group
        pwr_group = Adw.PreferencesGroup(title="Power & Session Actions", description="Every destructive power action requires confirmation.")
        power_buttons = [
            ("Lock Screen", "lock", "Lock the Phosh session immediately", False),
            ("Suspend", "suspend", "Put the phone into deep sleep (systemctl suspend)", False),
            ("Reboot", "reboot", "Restart the phone normally", True),
            ("Reboot to Bootloader / Fastboot", "bootloader", "Reboot into lk2nd / fastboot mode", True),
            ("Power Off", "poweroff", "Shut down the phone completely", True),
        ]
        for title, action, sub, destructive in power_buttons:
            row = Adw.ActionRow(title=title, subtitle=sub)
            btn = Gtk.Button(label=title.split()[0], valign=Gtk.Align.CENTER)
            if destructive:
                btn.add_css_class("destructive-action")
            btn.connect("clicked", lambda _b, t=title, a=action, d=destructive: self._confirm_power(t, a, d))
            row.add_suffix(btn)
            pwr_group.add(row)
        box.append(pwr_group)

        clamp.set_child(box)
        scroll.set_child(clamp)
        return scroll

    def _append_apk_log(self, line: str) -> None:
        buf = self.apk_output.get_buffer()
        buf.insert(buf.get_end_iter(), line)
        vadj = self.apk_scroll.get_vadjustment()
        vadj.set_value(vadj.get_upper())

    def _on_apk_stop(self, *_args) -> None:
        if self._apk_cancel_event is not None:
            self._apk_cancel_event.set()
            self.apk_status_lbl.set_text("Stopping...")

    def _on_apk_update_index(self, *_args) -> None:
        def _with_pw(pwd: str) -> None:
            self._apk_cancel_event = threading.Event()
            self.apk_spinner.start()
            self.apk_stop_btn.set_visible(True)
            self.apk_status_lbl.set_text("Refreshing APK package index (`apk update`)...")
            self.apk_output.get_buffer().set_text("$ sudo apk update\n")

            def _worker() -> None:
                try:
                    rc = self.window.bridge.apk_update_index_streaming(
                        pwd,
                        on_line=lambda ln, is_err: GLib.idle_add(self._append_apk_log, f"[stderr] {ln}" if is_err else ln),
                        use_laptop_net=self.apk_laptop_net_row.get_active(),
                        cancel_event=self._apk_cancel_event,
                    )
                    GLib.idle_add(self._after_apk_stream, rc == 0, "APK package index refreshed.", True)
                except Exception as exc:
                    GLib.idle_add(self._append_apk_log, f"\nError: {exc}\n")
                    GLib.idle_add(self._after_apk_stream, False, f"apk update failed: {exc}", False)

            threading.Thread(target=_worker, daemon=True).start()

        show_sudo_password_dialog(self.window, "apk update", _with_pw)

    def _on_check_upgrades(self, *_args) -> None:
        self.apk_output.get_buffer().set_text("Checking apk upgrades...")

        def _worker() -> None:
            try:
                items = self.window.bridge.check_apk_upgrades()
                GLib.idle_add(self._populate_upgrades, items)
            except Exception as exc:
                GLib.idle_add(self.apk_output.get_buffer().set_text, f"Error: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _populate_upgrades(self, items: list[dict[str, str]]) -> None:
        self._upgrade_checks.clear()
        while (child := self.upgrades_list_box.get_first_child()) is not None:
            self.upgrades_list_box.remove(child)

        if not items:
            self.upgrades_panel.set_visible(False)
            self.apk_output.get_buffer().set_text("All packages are up to date.")
            return

        self.upgrades_panel.set_visible(True)
        self.upgrades_count_lbl.set_text(f"{len(items)} upgrade(s) available")
        for it in items:
            pkg_name = it.get("name", "")
            inst = it.get("installed", "")
            avail = it.get("available", "")
            label = f"{pkg_name}   ({inst}  ->  {avail})" if inst and avail else it.get("raw", pkg_name)
            chk = Gtk.CheckButton(label=label, active=True)
            self.upgrades_list_box.append(chk)
            self._upgrade_checks.append((pkg_name, chk))

        raw_lines = "\n".join(it.get("raw", it.get("name", "")) for it in items)
        self.apk_output.get_buffer().set_text(raw_lines)

    def _set_all_upgrades_checked(self, active: bool) -> None:
        for _name, chk in self._upgrade_checks:
            chk.set_active(active)

    def _on_install_selected_upgrades(self, *_args) -> None:
        selected = [name for name, chk in self._upgrade_checks if chk.get_active() and name]
        if not selected:
            self.window.show_toast("Select at least one package to upgrade.")
            return
        self._run_apk_upgrade(selected)

    def _on_install_all_upgrades(self, *_args) -> None:
        self._run_apk_upgrade(None)

    def _run_apk_upgrade(self, package_names: list[str] | None) -> None:
        summary = f"apk add --upgrade ({len(package_names)} package(s))" if package_names else "apk upgrade (all packages)"

        def _with_pw(pwd: str) -> None:
            self._apk_cancel_event = threading.Event()
            self.install_sel_btn.set_sensitive(False)
            self.install_all_btn.set_sensitive(False)
            self.apk_spinner.start()
            self.apk_stop_btn.set_visible(True)
            self.apk_status_lbl.set_text(f"Running {summary}...")
            self.apk_output.get_buffer().set_text(f"$ sudo {summary}\n")

            def _worker() -> None:
                try:
                    rc = self.window.bridge.apk_upgrade_packages_streaming(
                        pwd,
                        package_names,
                        on_line=lambda ln, is_err: GLib.idle_add(self._append_apk_log, f"[stderr] {ln}" if is_err else ln),
                        use_laptop_net=self.apk_laptop_net_row.get_active(),
                        cancel_event=self._apk_cancel_event,
                    )
                    GLib.idle_add(self._after_apk_stream, rc == 0, f"Finished {summary} (exit {rc}).", rc == 0)
                except Exception as exc:
                    GLib.idle_add(self._append_apk_log, f"\nError: {exc}\n")
                    GLib.idle_add(self._after_apk_stream, False, f"APK upgrade failed: {exc}", False)

            threading.Thread(target=_worker, daemon=True).start()

        show_sudo_password_dialog(self.window, summary, _with_pw)

    def _after_apk_stream(self, ok: bool, message: str, recheck: bool) -> None:
        self.apk_spinner.stop()
        self.apk_stop_btn.set_visible(False)
        self.install_sel_btn.set_sensitive(True)
        self.install_all_btn.set_sensitive(True)
        self.apk_status_lbl.set_text("Completed" if ok else "Finished with errors")
        self._append_apk_log(f"\n--- {message} ---\n")
        self.window.show_toast(message)
        if recheck:
            self._on_check_upgrades()

    def _on_search_apk(self, query: str) -> None:
        self.apk_output.get_buffer().set_text("Listing installed packages...")

        def _worker() -> None:
            try:
                pkgs, total = self.window.bridge.list_apk_installed(query=query)
                header = f"Matched {total} installed package(s):\n"
                GLib.idle_add(self.apk_output.get_buffer().set_text, header + "\n".join(pkgs))
            except Exception as exc:
                GLib.idle_add(self.apk_output.get_buffer().set_text, f"Error: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_install_local_apk(self, *_args) -> None:
        dlg = Gtk.FileDialog(title="Select Local .apk Package")

        def _chosen(_d, res) -> None:
            try:
                gfile = dlg.open_finish(res)
            except Exception:
                return
            apk_path = Path(gfile.get_path())

            def _with_pw(pwd: str) -> None:
                self.apk_output.get_buffer().set_text(f"Uploading and installing {apk_path.name}...")

                def _worker() -> None:
                    try:
                        out = self.window.bridge.install_local_apk(apk_path, pwd)
                        GLib.idle_add(self.apk_output.get_buffer().set_text, out or "Installation succeeded.")
                        GLib.idle_add(self.window.show_toast, f"Installed {apk_path.name}")
                    except Exception as exc:
                        GLib.idle_add(self.apk_output.get_buffer().set_text, f"Install failed: {exc}")
                        GLib.idle_add(self.window.show_toast, f"APK install failed: {exc}")

                threading.Thread(target=_worker, daemon=True).start()

            show_sudo_password_dialog(self.window, f"apk add --allow-untrusted {apk_path.name}", _with_pw)

        dlg.open(self.window, None, _chosen)

    def _confirm_power(self, title: str, action: str, destructive: bool) -> None:
        def _proceed() -> None:
            def _run_action(sudo_pw: str | None) -> None:
                def _worker() -> None:
                    try:
                        self.window.bridge.power_action(action, sudo_password=sudo_pw)
                        GLib.idle_add(self.window.show_toast, f"Sent power action: {title}")
                    except Exception as exc:
                        GLib.idle_add(self.window.show_toast, f"{title} failed: {exc}")

                threading.Thread(target=_worker, daemon=True).start()

            if action == "lock":
                _run_action(None)
            else:
                show_sudo_password_dialog(self.window, f"Power action: {title}", _run_action)

        show_confirm_dialog(
            self.window,
            heading=f"{title}?",
            body=f"Are you sure you want to trigger '{title}' on the connected phone?",
            confirm_label=title,
            destructive=destructive,
            on_confirm=_proceed,
        )
