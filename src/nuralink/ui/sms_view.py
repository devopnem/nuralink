"""View 6: SMS Messages (Chatty + ModemManager) with virtualized threads, chat timeline, and USSD."""

from __future__ import annotations

import csv
import threading
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk  # noqa: E402

from nuralink.core.models import SmsMessage, SmsThread, phone_match_keys
from nuralink.ui.dialogs import UssdDialog, show_confirm_dialog, show_sudo_password_dialog


class SmsThreadObject(GObject.Object):
    """Lightweight GObject wrapper for virtualized SMS conversation rows."""

    def __init__(self, thread: SmsThread) -> None:
        super().__init__()
        self.thread = thread


class SmsView(Gtk.Box):
    """Split-pane SMS viewer with Chatty history, ModemManager sending, USSD runner, and thread export."""

    def __init__(self, window: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self._search_text = ""
        self._active_thread: SmsThread | None = None
        self._active_messages: list[SmsMessage] = []

        # Top Toolbar
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=10, margin_bottom=8, margin_start=14, margin_end=14)
        self.search_entry = Gtk.SearchEntry(placeholder_text="Search SMS conversations...", hexpand=True)
        self.search_entry.connect("search-changed", self._on_search_changed)

        ussd_btn = Gtk.Button(label="USSD Runner")
        ussd_btn.connect("clicked", self._on_open_ussd)

        exp_btn = Gtk.Button(label="Export Thread")
        exp_btn.connect("clicked", self._on_export_thread)

        del_thread_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete Conversation Thread")
        del_thread_btn.add_css_class("destructive-action")
        del_thread_btn.connect("clicked", self._on_delete_thread)

        ref_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh Threads")
        ref_btn.connect("clicked", lambda *_: self.refresh())

        for w in (self.search_entry, ussd_btn, exp_btn, del_thread_btn, ref_btn):
            bar.append(w)
        self.append(bar)

        # Split Pane
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True, hexpand=True, position=320)

        # Left: Virtualized conversation list
        self.store = Gio.ListStore.new(SmsThreadObject)
        self.custom_filter = Gtk.CustomFilter.new(self._filter_func)
        self.filter_model = Gtk.FilterListModel.new(self.store, self.custom_filter)
        self.selection = Gtk.SingleSelection.new(self.filter_model)
        self.selection.connect("selection-changed", self._on_thread_selected)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_setup)
        factory.connect("bind", self._on_bind)

        self.thread_list = Gtk.ListView.new(self.selection, factory)
        self.thread_list.add_css_class("navigation-sidebar")
        left_scroll = Gtk.ScrolledWindow(vexpand=True)
        left_scroll.set_child(self.thread_list)
        paned.set_start_child(left_scroll)

        # Right: Chat timeline + compose bar
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, vexpand=True, hexpand=True)

        header_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=10, margin_bottom=8, margin_start=16, margin_end=16)
        self.recipient_entry = Gtk.Entry(placeholder_text="Recipient phone number (e.g. +213...)", hexpand=True)
        self.peer_label = Gtk.Label(label="", xalign=1)
        self.peer_label.add_css_class("dim-label")
        header_bar.append(self.recipient_entry)
        header_bar.append(self.peer_label)
        right_box.append(header_bar)

        self.chat_scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=14, margin_start=16, margin_end=16)
        self.chat_scroll.set_child(self.chat_box)
        right_box.append(self.chat_scroll)

        # Compose bar
        compose = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=8, margin_bottom=12, margin_start=16, margin_end=16)
        self.msg_entry = Gtk.Entry(placeholder_text="Type an SMS message...", hexpand=True)
        self.msg_entry.connect("activate", self._on_send_sms)
        self.send_btn = Gtk.Button(label="Send SMS")
        self.send_btn.add_css_class("suggested-action")
        self.send_btn.connect("clicked", self._on_send_sms)
        compose.append(self.msg_entry)
        compose.append(self.send_btn)
        right_box.append(compose)

        paned.set_end_child(right_box)
        self.append(paned)

    def _on_setup(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        peer_lbl = Gtk.Label(xalign=0, hexpand=True, ellipsize=3)
        peer_lbl.add_css_class("heading")
        time_lbl = Gtk.Label(xalign=1)
        time_lbl.add_css_class("dim-label")
        time_lbl.add_css_class("caption")
        top.append(peer_lbl)
        top.append(time_lbl)

        preview_lbl = Gtk.Label(xalign=0, ellipsize=3)
        preview_lbl.add_css_class("dim-label")
        preview_lbl.add_css_class("caption")
        box.append(top)
        box.append(preview_lbl)
        box._widgets = (peer_lbl, time_lbl, preview_lbl)  # type: ignore[attr-defined]
        list_item.set_child(box)

    def _on_bind(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        obj: SmsThreadObject = list_item.get_item()
        th = obj.thread
        box: Gtk.Box = list_item.get_child()
        peer_lbl, time_lbl, preview_lbl = box._widgets  # type: ignore[attr-defined]
        peer_lbl.set_text(th.display_name or th.peer)
        time_lbl.set_text(th.last_timestamp[:16])
        preview_lbl.set_text(th.last_message.replace("\n", " "))

    def _filter_func(self, item: SmsThreadObject) -> bool:
        if not self._search_text:
            return True
        th = item.thread
        return self._search_text in f"{th.display_name} {th.peer} {th.last_message}".lower()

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
                threads = self.window.bridge.list_sms_threads()
                GLib.idle_add(self._apply_threads, threads)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"SMS error: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_threads(self, threads: list[SmsThread]) -> None:
        self.store.splice(0, self.store.get_n_items(), [SmsThreadObject(t) for t in threads])
        if threads:
            self.selection.set_selected(0)
            self._load_thread(threads[0])

    def focus_number(self, number: str) -> None:
        """Select an existing thread matching `number`, or prefill recipient for a new SMS."""
        target_keys = set(phone_match_keys(number))
        for idx in range(self.filter_model.get_n_items()):
            obj: SmsThreadObject = self.filter_model.get_item(idx)
            if target_keys & set(phone_match_keys(obj.thread.peer)):
                self.selection.set_selected(idx)
                self._load_thread(obj.thread)
                self.msg_entry.grab_focus()
                return
        self.recipient_entry.set_text(number)
        self.peer_label.set_text(self.window.bridge.resolve_contact_name(number) or "New Conversation")
        self.msg_entry.grab_focus()

    def _on_thread_selected(self, _sel, _pos, _n) -> None:
        item = self.selection.get_selected_item()
        if isinstance(item, SmsThreadObject):
            self._load_thread(item.thread)

    def _load_thread(self, thread: SmsThread) -> None:
        self._active_thread = thread
        self.recipient_entry.set_text(thread.peer)
        self.peer_label.set_text(thread.display_name if thread.display_name != thread.peer else "")

        def _worker() -> None:
            try:
                msgs = self.window.bridge.list_sms_messages(thread.thread_id)
                GLib.idle_add(self._render_messages, msgs)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Could not load messages: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _render_messages(self, messages: list[SmsMessage]) -> None:
        self._active_messages = messages
        while (child := self.chat_box.get_first_child()) is not None:
            self.chat_box.remove(child)

        for msg in messages:
            is_out = msg.direction == "outgoing"
            bubble = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=4,
                halign=Gtk.Align.END if is_out else Gtk.Align.START,
            )
            bubble.add_css_class("chat-bubble-out" if is_out else "chat-bubble-in")

            body_lbl = Gtk.Label(label=msg.body, xalign=0, wrap=True, selectable=True, max_width_chars=52)
            meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ts_lbl = Gtk.Label(label=msg.timestamp, xalign=1 if is_out else 0, hexpand=True)
            ts_lbl.add_css_class("dim-label")
            ts_lbl.add_css_class("caption")
            del_msg_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete this SMS")
            del_msg_btn.add_css_class("flat")
            del_msg_btn.connect("clicked", lambda _b, m=msg: self._on_delete_message(m))
            meta_row.append(ts_lbl)
            meta_row.append(del_msg_btn)

            bubble.append(body_lbl)
            bubble.append(meta_row)
            self.chat_box.append(bubble)

        # Scroll to bottom
        GLib.idle_add(self._scroll_chat_bottom)

    def _scroll_chat_bottom(self) -> bool:
        vadj = self.chat_scroll.get_vadjustment()
        vadj.set_value(vadj.get_upper())
        return False

    def _on_send_sms(self, *_args) -> None:
        number = self.recipient_entry.get_text().strip()
        text = self.msg_entry.get_text().strip()
        if not number or not text:
            self.window.show_toast("Enter both a recipient number and message text.")
            return
        self.send_btn.set_sensitive(False)

        def _worker() -> None:
            try:
                self.window.bridge.send_sms(number, text)
                GLib.idle_add(self._after_send, text)
            except Exception as exc:
                msg = str(exc)
                if "needs_sudo_modem" in msg.lower() or "not enabled" in msg.lower():
                    GLib.idle_add(self._prompt_enable_modem_and_resend, number, text)
                else:
                    GLib.idle_add(self._after_send_error, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _after_send(self, sent_text: str) -> None:
        self.send_btn.set_sensitive(True)
        self.msg_entry.set_text("")
        self.window.show_toast("SMS sent via ModemManager.")
        # Optimistically append sent bubble
        bubble = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, halign=Gtk.Align.END)
        bubble.add_css_class("chat-bubble-out")
        bubble.append(Gtk.Label(label=sent_text, xalign=0, wrap=True, selectable=True, max_width_chars=52))
        ts = Gtk.Label(label="Just now", xalign=1)
        ts.add_css_class("dim-label")
        ts.add_css_class("caption")
        bubble.append(ts)
        self.chat_box.append(bubble)
        GLib.idle_add(self._scroll_chat_bottom)


    def _prompt_enable_modem_and_resend(self, number: str, text: str) -> None:
        self.send_btn.set_sensitive(True)

        def _with_pw(pwd: str) -> None:
            self.send_btn.set_sensitive(False)

            def _worker() -> None:
                try:
                    self.window.bridge.enable_modem_sudo(pwd)
                    import time
                    time.sleep(1.5)
                    self.window.bridge.send_sms(number, text)
                    GLib.idle_add(self._after_send, text)
                except Exception as exc:
                    GLib.idle_add(self._after_send_error, str(exc))

            threading.Thread(target=_worker, daemon=True).start()

        show_sudo_password_dialog(
            self.window,
            "Enable cellular modem (`mmcli -m any -e`) to send SMS",
            _with_pw,
        )

    def _after_send_error(self, err: str) -> None:
        self.send_btn.set_sensitive(True)
        self.window.show_toast(f"SMS send failed: {err}")

    def _on_open_ussd(self, *_args) -> None:
        def _runner(code: str, cb) -> None:
            def _worker() -> None:
                try:
                    resp = self.window.bridge.run_ussd(code)
                    GLib.idle_add(cb, resp, None)
                except Exception as exc:
                    GLib.idle_add(cb, "", str(exc))

            threading.Thread(target=_worker, daemon=True).start()

        UssdDialog(_runner).present(self.window)

    def _on_export_thread(self, *_args) -> None:
        if not self._active_messages:
            self.window.show_toast("Select a conversation to export.")
            return
        peer = (self._active_thread.peer if self._active_thread else "sms").replace("+", "")
        dlg = Gtk.FileDialog(title="Export SMS Thread (.txt or .csv)", initial_name=f"sms-{peer}.txt")

        def _chosen(_d, res) -> None:
            try:
                gfile = dlg.save_finish(res)
            except Exception:
                return
            dest = Path(gfile.get_path())
            try:
                if dest.suffix.lower() == ".csv":
                    with dest.open("w", newline="", encoding="utf-8") as fh:
                        w = csv.writer(fh)
                        w.writerow(["Timestamp", "Direction", "Sender", "Message"])
                        for m in self._active_messages:
                            w.writerow([m.timestamp, m.direction, m.sender, m.body])
                else:
                    lines = [
                        f"[{m.timestamp}] {'Me' if m.direction == 'outgoing' else (m.sender or peer)}: {m.body}"
                        for m in self._active_messages
                    ]
                    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
                self.window.show_toast(f"Exported {len(self._active_messages)} messages to {dest.name}")
            except OSError as exc:
                self.window.show_toast(f"Export failed: {exc}")

        dlg.save(self.window, None, _chosen)

    def _on_delete_message(self, msg: SmsMessage) -> None:
        if not msg.id:
            self.window.show_toast("Cannot delete message without an ID.")
            return

        def _do() -> None:
            def _worker() -> None:
                try:
                    self.window.bridge.delete_sms_message(msg.id)
                    GLib.idle_add(self.window.show_toast, "SMS message deleted (backup created).")
                    if self._active_thread:
                        GLib.idle_add(self._load_thread, self._active_thread)
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"Delete SMS failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        show_confirm_dialog(
            self.window,
            heading="Delete SMS Message?",
            body="Remove this message from Chatty history? A timestamped backup of chatty-history.db will be saved first.",
            confirm_label="Delete",
            destructive=True,
            on_confirm=_do,
        )

    def _on_delete_thread(self, *_args) -> None:
        if not self._active_thread:
            self.window.show_toast("Select a conversation thread first.")
            return
        th = self._active_thread

        def _do() -> None:
            def _worker() -> None:
                try:
                    self.window.bridge.delete_sms_thread(th.thread_id)
                    GLib.idle_add(self.window.show_toast, f"Deleted conversation with {th.display_name or th.peer}.")
                    GLib.idle_add(self._clear_chat_and_refresh)
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"Delete thread failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        show_confirm_dialog(
            self.window,
            heading=f"Delete conversation with {th.display_name or th.peer}?",
            body="Permanently remove all messages in this thread from Chatty history? A timestamped backup will be created first.",
            confirm_label="Delete Thread",
            destructive=True,
            on_confirm=_do,
        )

    def _clear_chat_and_refresh(self) -> None:
        self._active_thread = None
        self._active_messages = []
        while (child := self.chat_box.get_first_child()) is not None:
            self.chat_box.remove(child)
        self.refresh()
