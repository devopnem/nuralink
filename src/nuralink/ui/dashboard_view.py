"""View 1: Dashboard & System Telemetry + Quick Actions Bar."""

from __future__ import annotations

import threading
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from nuralink.ui.dialogs import show_open_url_dialog


def _fmt_uptime(seconds: int) -> str:
    days, rem = divmod(max(0, seconds), 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{mins}m")
    return " ".join(parts)


class DashboardView(Gtk.Box):
    """Live telemetry dashboard and quick-actions bar for the connected phone."""

    def __init__(self, window: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self._timer_id: int | None = None
        self._loading = False

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=980, margin_top=18, margin_bottom=24, margin_start=18, margin_end=18)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)

        # Top Controls Row
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.device_title = Gtk.Label(label="Device Telemetry", xalign=0, hexpand=True)
        self.device_title.add_css_class("title-2")

        self.auto_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.auto_switch.set_active(window.config_mgr.config.dashboard_auto_refresh)
        self.auto_switch.connect("notify::active", self._on_auto_toggled)
        auto_lbl = Gtk.Label(label="Auto-refresh")
        auto_lbl.add_css_class("dim-label")

        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh Telemetry")
        self.refresh_btn.connect("clicked", lambda *_: self.refresh())

        top_bar.append(self.device_title)
        top_bar.append(auto_lbl)
        top_bar.append(self.auto_switch)
        top_bar.append(self.refresh_btn)
        content.append(top_bar)

        # Quick Actions Bar
        qa_group = Adw.PreferencesGroup(title="Quick Actions")
        qa_flow = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE,
            column_spacing=8,
            row_spacing=8,
            max_children_per_line=5,
            homogeneous=False,
        )
        actions = [
            ("Push Clipboard", "edit-paste-symbolic", self._on_push_clipboard),
            ("Pull Clipboard", "edit-copy-symbolic", self._on_pull_clipboard),
            ("Open URL on Phone", "web-browser-symbolic", self._on_open_url),
            ("Open in GNOME Files", "folder-remote-symbolic", self._on_open_files),
            ("Open SSH Terminal", "utilities-terminal-symbolic", self._on_open_terminal),
        ]
        for label, icon, cb in actions:
            btn = Gtk.Button()
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            inner.append(Gtk.Image.new_from_icon_name(icon))
            inner.append(Gtk.Label(label=label))
            btn.set_child(inner)
            btn.connect("clicked", cb)
            qa_flow.append(btn)
        qa_group.add(qa_flow)
        content.append(qa_group)

        # Summary Cards Grid (2x2)
        grid = Gtk.Grid(column_spacing=14, row_spacing=14, column_homogeneous=True)
        self.battery_val, self.battery_sub, bat_card = self._make_card("Battery", "battery-good-symbolic")
        self.cpu_val, self.cpu_sub, cpu_card = self._make_card("CPU & Memory", "computer-symbolic")
        self.disk_val, self.disk_sub, disk_card = self._make_card("Storage", "drive-harddisk-symbolic")
        self.modem_val, self.modem_sub, modem_card = self._make_card("Cellular Modem", "network-cellular-signal-good-symbolic")

        grid.attach(bat_card, 0, 0, 1, 1)
        grid.attach(cpu_card, 1, 0, 1, 1)
        grid.attach(disk_card, 0, 1, 1, 1)
        grid.attach(modem_card, 1, 1, 1, 1)
        content.append(grid)

        # System & Kernel Details
        sys_group = Adw.PreferencesGroup(title="System Overview")
        self.kernel_row = Adw.ActionRow(title="Kernel & Architecture", subtitle="—")
        self.uptime_row = Adw.ActionRow(title="Uptime", subtitle="—")
        self.zram_row = Adw.ActionRow(title="Memory & ZRAM", subtitle="—")
        sys_group.add(self.kernel_row)
        sys_group.add(self.uptime_row)
        sys_group.add(self.zram_row)
        content.append(sys_group)

        # Deep-Sleep Diagnostics
        sleep_group = Adw.PreferencesGroup(
            title="Deep-Sleep Diagnostics",
            description="Kernel suspend counters (/sys/power/suspend_stats) and active systemd-inhibit locks.",
        )
        self.suspend_row = Adw.ActionRow(title="Suspend Stats", subtitle="—")
        self.inhibit_expander = Adw.ExpanderRow(title="Active Sleep Inhibitors", subtitle="0 active")
        self.inhibit_label = Gtk.Label(label="None", xalign=0, wrap=True, margin_top=8, margin_bottom=10, margin_start=14, margin_end=14)
        self.inhibit_label.add_css_class("monospace-log")
        self.inhibit_expander.add_row(self.inhibit_label)
        sleep_group.add(self.suspend_row)
        sleep_group.add(self.inhibit_expander)
        content.append(sleep_group)

        clamp.set_child(content)
        scrolled.set_child(clamp)
        self.append(scrolled)

        self.reschedule_timer()

    def _make_card(self, title: str, icon_name: str) -> tuple[Gtk.Label, Gtk.Label, Gtk.Box]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("card")
        card.add_css_class("metric-card")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr.append(Gtk.Image.new_from_icon_name(icon_name))
        tl = Gtk.Label(label=title, xalign=0)
        tl.add_css_class("heading")
        hdr.append(tl)
        card.append(hdr)

        val = Gtk.Label(label="—", xalign=0)
        val.add_css_class("metric-value")
        sub = Gtk.Label(label="Waiting for device...", xalign=0, wrap=True)
        sub.add_css_class("dim-label")
        card.append(val)
        card.append(sub)
        return val, sub, card

    def reschedule_timer(self) -> None:
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        cfg = self.window.config_mgr.config
        self.auto_switch.set_active(cfg.dashboard_auto_refresh)
        if cfg.dashboard_auto_refresh:
            self._timer_id = GLib.timeout_add_seconds(
                max(3, cfg.dashboard_refresh_seconds),
                self._on_timer_tick,
            )

    def _on_timer_tick(self) -> bool:
        if self.get_mapped() and self.window.is_connected:
            self.refresh(silent=True)
        return True

    def _on_auto_toggled(self, sw: Gtk.Switch, _pspec) -> None:
        self.window.config_mgr.config.dashboard_auto_refresh = sw.get_active()
        self.window.config_mgr.save()
        self.reschedule_timer()

    def refresh(self, *, silent: bool = False) -> None:
        if self._loading:
            return
        self._loading = True
        self.refresh_btn.set_sensitive(False)

        def _worker() -> None:
            try:
                data = self.window.bridge.get_telemetry()
                GLib.idle_add(self._apply_telemetry, data)
            except Exception as exc:
                GLib.idle_add(self._on_error, str(exc), silent)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_error(self, msg: str, silent: bool) -> None:
        self._loading = False
        self.refresh_btn.set_sensitive(True)
        if not silent:
            self.window.show_toast(f"Telemetry error: {msg}")

    def _apply_telemetry(self, data: dict[str, Any]) -> None:
        self._loading = False
        self.refresh_btn.set_sensitive(True)

        host = data.get("hostname", "Nura")
        self.device_title.set_text(f"{host} — Telemetry")

        # Battery
        bat = data.get("battery", {})
        if bat.get("present"):
            cap = bat.get("capacity")
            status = bat.get("status", "Unknown")
            self.battery_val.set_text(f"{cap}% ({status})" if cap is not None else status)
            details: list[str] = []
            if bat.get("current_ma") is not None:
                details.append(f"{bat['current_ma']} mA")
            if bat.get("voltage_v") is not None:
                details.append(f"{bat['voltage_v']} V")
            if bat.get("temp_c") is not None:
                details.append(f"{bat['temp_c']} °C")
            self.battery_sub.set_text(" · ".join(details) if details else bat.get("health", ""))
        else:
            self.battery_val.set_text("No Battery")
            self.battery_sub.set_text("Power supply telemetry unavailable")

        # CPU & Memory
        loads = data.get("loadavg", ["0.00", "0.00", "0.00"])
        cpus = data.get("cpu_count", 1)
        mem = data.get("memory", {})
        self.cpu_val.set_text(f"Load {loads[0]}")
        self.cpu_sub.set_text(
            f"{cpus} cores · 5m {loads[1]} · RAM {mem.get('used_mb', 0):.0f}/{mem.get('total_mb', 0):.0f} MB"
        )

        # Disk
        root = data.get("disk_root", {})
        home = data.get("disk_home", {})
        self.disk_val.set_text(f"{root.get('percent', 0):.0f}% Root")
        self.disk_sub.set_text(
            f"/ {root.get('used_gb', 0):.1f}/{root.get('total_gb', 0):.1f} GB · "
            f"/home {home.get('used_gb', 0):.1f}/{home.get('total_gb', 0):.1f} GB"
        )

        # Modem
        modem = data.get("modem", {})
        if modem.get("available"):
            sig = modem.get("signal_quality")
            op = modem.get("operator", "—")
            tech = modem.get("technology", "—")
            self.modem_val.set_text(f"{op} ({tech})")
            sig_txt = f"Signal {sig}%" if sig is not None else "Signal —"
            self.modem_sub.set_text(f"{sig_txt} · SIM: {modem.get('sim_status', '—')} · {modem.get('state', '')}")
        else:
            self.modem_val.set_text("Unavailable")
            self.modem_sub.set_text("ModemManager not detected or modem off")

        # System rows
        self.kernel_row.set_subtitle(f"{data.get('kernel', '—')} ({data.get('arch', '')})")
        self.uptime_row.set_subtitle(_fmt_uptime(int(data.get("uptime_seconds", 0))))
        self.zram_row.set_subtitle(
            f"RAM {mem.get('used_mb', 0):.0f} / {mem.get('total_mb', 0):.0f} MB · "
            f"Swap {mem.get('swap_used_mb', 0):.0f} / {mem.get('swap_total_mb', 0):.0f} MB · "
            f"ZRAM {mem.get('zram_compr_mb', 0):.1f} MB compressed ({mem.get('zram_orig_mb', 0):.1f} MB orig)"
        )

        # Deep sleep
        ds = data.get("deep_sleep", {})
        succ = ds.get("success")
        fail = ds.get("fail")
        if succ is not None or fail is not None:
            last_dev = ds.get("last_failed_dev")
            extra = f" · Last failed: {last_dev}" if last_dev else ""
            self.suspend_row.set_subtitle(f"Success: {succ if succ is not None else '—'} · Failed: {fail if fail is not None else '—'}{extra}")
        else:
            self.suspend_row.set_subtitle("Suspend stats unavailable")

        inhibs = ds.get("inhibitors", [])
        self.inhibit_expander.set_subtitle(f"{len(inhibs)} active")
        self.inhibit_label.set_text("\n".join(inhibs) if inhibs else "No active systemd-inhibit locks.")

    # Quick Actions
    def _on_push_clipboard(self, *_args) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        cb = display.get_clipboard()

        def _got_text(_cb, res) -> None:
            try:
                text = cb.read_text_finish(res)
            except Exception as exc:
                self.window.show_toast(f"Could not read desktop clipboard: {exc}")
                return
            if not text:
                self.window.show_toast("Desktop clipboard is empty.")
                return

            def _worker() -> None:
                try:
                    self.window.bridge.push_clipboard(text)
                    GLib.idle_add(self.window.show_toast, f"Pushed {len(text)} chars to phone clipboard.")
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"Clipboard push failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        cb.read_text_async(None, _got_text)

    def _on_pull_clipboard(self, *_args) -> None:
        def _worker() -> None:
            try:
                text = self.window.bridge.pull_clipboard()
                GLib.idle_add(self._set_desktop_clipboard, text)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Clipboard pull failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _set_desktop_clipboard(self, text: str) -> None:
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
            self.window.show_toast(f"Pulled {len(text)} chars from phone clipboard.")

    def _on_open_url(self, *_args) -> None:
        def _submit(url: str) -> None:
            def _worker() -> None:
                try:
                    self.window.bridge.open_url(url)
                    GLib.idle_add(self.window.show_toast, f"Opened on phone: {url}")
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"Open URL failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        show_open_url_dialog(self.window, _submit)

    def _on_open_files(self, *_args) -> None:
        def _worker() -> None:
            ok, msg = self.window.bridge.open_in_gnome_files()
            GLib.idle_add(
                self.window.show_toast,
                f"Opened {msg}" if ok else f"GNOME Files error: {msg}",
            )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_open_terminal(self, *_args) -> None:
        ok, err = self.window.ssh.open_external_terminal(
            preferred_terminal=self.window.config_mgr.config.preferred_terminal,
            run_copy_id=False,
        )
        if not ok:
            self.window.show_toast(err)
