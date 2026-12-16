"""View 5: Call Log (GNOME Calls) with virtualized Gtk.ListView and contact resolution."""

from __future__ import annotations

import csv
import threading
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from nuralink.core.models import CallRecord


def _fmt_duration(seconds: int) -> str:
    if seconds <= 0:
        return "0s"
    mins, secs = divmod(seconds, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}h {mins}m {secs}s"
    if mins:
        return f"{mins}m {secs}s"
    return f"{secs}s"


class CallRowObject(GObject.Object):
    """Lightweight GObject wrapper for virtualized call log rows."""

    def __init__(self, record: CallRecord) -> None:
        super().__init__()
        self.record = record


class CallsView(Gtk.Box):
    """Virtualized GNOME Calls history viewer with filters, dial, SMS jump, and CSV export."""

    def __init__(self, window: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self._direction_filter = "all"
        self._search_text = ""
        self._all_records: list[CallRecord] = []

        # Toolbar
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=10, margin_bottom=8, margin_start=14, margin_end=14)
        self.search_entry = Gtk.SearchEntry(placeholder_text="Search contact or number...", hexpand=True)
        self.search_entry.connect("search-changed", self._on_search_changed)

        filter_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        filter_box.add_css_class("linked")
        first_btn: Gtk.ToggleButton | None = None
        for key, label in (("all", "All"), ("incoming", "Incoming"), ("outgoing", "Outgoing"), ("missed", "Missed")):
            btn = Gtk.ToggleButton(label=label)
            if first_btn is None:
                first_btn = btn
                btn.set_active(True)
            else:
                btn.set_group(first_btn)
            btn.connect("toggled", self._on_filter_toggled, key)
            filter_box.append(btn)

        export_btn = Gtk.Button(label="Export CSV")
        export_btn.connect("clicked", self._on_export_csv)

        ref_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh Call Log")
        ref_btn.connect("clicked", lambda *_: self.refresh())

        for w in (self.search_entry, filter_box, export_btn, ref_btn):
            bar.append(w)
        self.append(bar)

        # Virtualized ListView
        self.store = Gio.ListStore.new(CallRowObject)
        self.custom_filter = Gtk.CustomFilter.new(self._filter_func)
        self.filter_model = Gtk.FilterListModel.new(self.store, self.custom_filter)
        self.selection = Gtk.NoSelection.new(self.filter_model)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_setup)
        factory.connect("bind", self._on_bind)

        self.list_view = Gtk.ListView.new(self.selection, factory)
        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_child(self.list_view)
        self.append(scrolled)

    def _on_setup(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, margin_top=8, margin_bottom=8, margin_start=16, margin_end=16)

        icon = Gtk.Image(pixel_size=20)
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title_lbl = Gtk.Label(xalign=0, ellipsize=3)
        title_lbl.add_css_class("heading")
        sub_lbl = Gtk.Label(xalign=0, ellipsize=3)
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("caption")
        text_box.append(title_lbl)
        text_box.append(sub_lbl)

        meta_lbl = Gtk.Label(xalign=1)
        meta_lbl.add_css_class("dim-label")

        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        dial_btn = Gtk.Button(icon_name="call-start-symbolic", tooltip_text="Dial on Phone")
        dial_btn.add_css_class("flat")
        sms_btn = Gtk.Button(icon_name="mail-send-symbolic", tooltip_text="Open SMS Thread")
        sms_btn.add_css_class("flat")
        copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy Number")
        copy_btn.add_css_class("flat")
        add_btn = Gtk.Button(icon_name="contact-new-symbolic", tooltip_text="Add to Contacts")
        add_btn.add_css_class("flat")

        for b in (dial_btn, sms_btn, copy_btn, add_btn):
            actions_box.append(b)

        row.append(icon)
        row.append(text_box)
        row.append(meta_lbl)
        row.append(actions_box)

        row._widgets = (icon, title_lbl, sub_lbl, meta_lbl, dial_btn, sms_btn, copy_btn, add_btn)  # type: ignore[attr-defined]
        row._handlers = []  # type: ignore[attr-defined]
        list_item.set_child(row)

    def _on_bind(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        obj: CallRowObject = list_item.get_item()
        rec = obj.record
        row: Gtk.Box = list_item.get_child()
        icon, title_lbl, sub_lbl, meta_lbl, dial_btn, sms_btn, copy_btn, add_btn = row._widgets  # type: ignore[attr-defined]

        # Disconnect prior handlers on recycled row widgets
        for widget, hid in row._handlers:  # type: ignore[attr-defined]
            widget.disconnect(hid)
        row._handlers.clear()  # type: ignore[attr-defined]

        icon_map = {
            "incoming": "call-incoming-symbolic",
            "outgoing": "call-outgoing-symbolic",
            "missed": "call-missed-symbolic",
        }
        icon.set_from_icon_name(icon_map.get(rec.direction, "call-start-symbolic"))
        if rec.direction == "missed":
            icon.add_css_class("error")
        else:
            icon.remove_css_class("error")

        display = rec.contact_name or rec.target or "Unknown"
        title_lbl.set_text(display)
        sub_lbl.set_text(f"{rec.target} · {rec.direction.title()}" if rec.contact_name else rec.direction.title())
        meta_lbl.set_text(f"{rec.timestamp}  ·  {_fmt_duration(rec.duration)}")

        row._handlers.append((dial_btn, dial_btn.connect("clicked", lambda _b, n=rec.target: self._dial(n))))  # type: ignore[attr-defined]
        row._handlers.append((sms_btn, sms_btn.connect("clicked", lambda _b, n=rec.target: self.window.open_sms_for_number(n))))  # type: ignore[attr-defined]
        row._handlers.append((copy_btn, copy_btn.connect("clicked", lambda _b, n=rec.target: self._copy_number(n))))  # type: ignore[attr-defined]
        row._handlers.append((add_btn, add_btn.connect("clicked", lambda _b, n=rec.target: self.window.open_new_contact_with_number(n))))  # type: ignore[attr-defined]

    def _filter_func(self, item: CallRowObject) -> bool:
        rec = item.record
        if self._direction_filter != "all" and rec.direction != self._direction_filter:
            return False
        if self._search_text:
            blob = f"{rec.contact_name} {rec.target} {rec.timestamp}".lower()
            return self._search_text in blob
        return True

    def _on_filter_toggled(self, btn: Gtk.ToggleButton, key: str) -> None:
        if btn.get_active():
            self._direction_filter = key
            self.custom_filter.changed(Gtk.FilterChange.DIFFERENT)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_text = entry.get_text().strip().lower()
        self.custom_filter.changed(Gtk.FilterChange.DIFFERENT)

    def refresh(self) -> None:
        def _worker() -> None:
            try:
                if not self.window.bridge.cached_contacts:
                    try:
                        self.window.bridge.list_contacts()
                    except Exception:
                        pass
                records = self.window.bridge.list_calls()
                GLib.idle_add(self._apply_records, records)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Call log error: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_records(self, records: list[CallRecord]) -> None:
        self._all_records = records
        self.store.splice(0, self.store.get_n_items(), [CallRowObject(r) for r in records])

    def _copy_number(self, number: str) -> None:
        display = Gdk.Display.get_default()
        if display is not None and number:
            display.get_clipboard().set(number)
            self.window.show_toast(f"Copied {number}")

    def _dial(self, number: str) -> None:
        if not number:
            return

        def _worker() -> None:
            try:
                self.window.bridge.dial_number(number)
                GLib.idle_add(self.window.show_toast, f"Dialing {number} on phone...")
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Dial failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_export_csv(self, *_args) -> None:
        if not self._all_records:
            self.window.show_toast("No call records to export.")
            return
        dlg = Gtk.FileDialog(title="Export Call Log (.csv)", initial_name="nura-call-log.csv")

        def _chosen(_d, res) -> None:
            try:
                gfile = dlg.save_finish(res)
            except Exception:
                return
            dest = Path(gfile.get_path())
            try:
                with dest.open("w", newline="", encoding="utf-8") as fh:
                    writer = csv.writer(fh)
                    writer.writerow(["ID", "Contact", "Number", "Direction", "Timestamp", "Duration (s)"])
                    for r in self._all_records:
                        writer.writerow([r.id, r.contact_name, r.target, r.direction, r.timestamp, r.duration])
                self.window.show_toast(f"Exported {len(self._all_records)} call records to {dest.name}")
            except OSError as exc:
                self.window.show_toast(f"CSV export failed: {exc}")

        dlg.save(self.window, None, _chosen)
