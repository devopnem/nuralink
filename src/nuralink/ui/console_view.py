"""View 8: Command Console & Custom Macros with live streaming SSH output."""

from __future__ import annotations

import threading
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from nuralink.core.models import MacroItem
from nuralink.ui.dialogs import MacroEditorDialog, show_confirm_dialog, show_sudo_password_dialog


class ConsoleView(Gtk.Box):
    """Streaming remote command runner and reusable one-click shell macro manager."""

    def __init__(self, window: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self._cancel_event: threading.Event | None = None
        self._macro_rows: list[Gtk.Widget] = []

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True, hexpand=True, position=310)

        # Left pane: Custom Macros
        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=14, margin_start=14, margin_end=10)
        m_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        m_lbl = Gtk.Label(label="Custom Macros", xalign=0, hexpand=True)
        m_lbl.add_css_class("title-4")
        add_btn = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add Macro")
        add_btn.add_css_class("flat")
        add_btn.connect("clicked", self._on_add_macro)
        m_hdr.append(m_lbl)
        m_hdr.append(add_btn)
        left_box.append(m_hdr)

        m_scroll = Gtk.ScrolledWindow(vexpand=True)
        self.macros_group = Adw.PreferencesGroup()
        m_scroll.set_child(self.macros_group)
        left_box.append(m_scroll)
        paned.set_start_child(left_box)

        # Right pane: Streaming command runner
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=14, margin_start=10, margin_end=14)

        cmd_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cmd_entry = Gtk.Entry(placeholder_text="Run shell command on Nura (e.g. uname -a)...", hexpand=True)
        self.cmd_entry.connect("activate", self._on_run_clicked)

        self.sudo_chk = Gtk.CheckButton(label="sudo")
        self.run_btn = Gtk.Button(label="Run")
        self.run_btn.add_css_class("suggested-action")
        self.run_btn.connect("clicked", self._on_run_clicked)

        self.stop_btn = Gtk.Button(label="Stop", visible=False)
        self.stop_btn.add_css_class("destructive-action")
        self.stop_btn.connect("clicked", self._on_stop)

        term_btn = Gtk.Button(icon_name="utilities-terminal-symbolic", tooltip_text="Open Full Interactive SSH Terminal")
        term_btn.connect("clicked", self._on_open_terminal)

        clear_btn = Gtk.Button(icon_name="edit-clear-all-symbolic", tooltip_text="Clear Output")
        clear_btn.add_css_class("flat")
        clear_btn.connect("clicked", lambda *_: self.output_view.get_buffer().set_text(""))

        for w in (self.cmd_entry, self.sudo_chk, self.run_btn, self.stop_btn, term_btn, clear_btn):
            cmd_bar.append(w)
        right_box.append(cmd_bar)

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scroll.add_css_class("card")
        self.output_view = Gtk.TextView(
            editable=False,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            left_margin=12,
            right_margin=12,
            top_margin=10,
            bottom_margin=10,
        )
        self.output_view.add_css_class("monospace-log")
        scroll.set_child(self.output_view)
        right_box.append(scroll)

        paned.set_end_child(right_box)
        self.append(paned)

        self.rebuild_macros()

    def rebuild_macros(self) -> None:
        for w in self._macro_rows:
            self.macros_group.remove(w)
        self._macro_rows.clear()

        for macro in self.window.config_mgr.config.macros:
            badge = " [sudo]" if macro.use_sudo else ""
            row = Adw.ActionRow(
                title=f"{macro.title}{badge}",
                subtitle=macro.description or macro.command,
            )
            run_b = Gtk.Button(icon_name="media-playback-start-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Run Macro")
            run_b.add_css_class("flat")
            run_b.connect("clicked", lambda _b, m=macro: self._run_macro(m))

            edit_b = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Edit Macro")
            edit_b.add_css_class("flat")
            edit_b.connect("clicked", lambda _b, m=macro: self._on_edit_macro(m))

            del_b = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Delete Macro")
            del_b.add_css_class("flat")
            del_b.connect("clicked", lambda _b, m=macro: self._on_delete_macro(m))

            for b in (run_b, edit_b, del_b):
                row.add_suffix(b)
            self.macros_group.add(row)
            self._macro_rows.append(row)

    def _on_add_macro(self, *_args) -> None:
        def _save(item: MacroItem) -> None:
            self.window.config_mgr.config.macros.append(item)
            self.window.config_mgr.save()
            self.rebuild_macros()

        MacroEditorDialog(None, _save).present(self.window)

    def _on_edit_macro(self, macro: MacroItem) -> None:
        def _save(updated: MacroItem) -> None:
            items = self.window.config_mgr.config.macros
            for i, m in enumerate(items):
                if m.id == updated.id:
                    items[i] = updated
                    break
            self.window.config_mgr.save()
            self.rebuild_macros()

        MacroEditorDialog(macro, _save).present(self.window)

    def _on_delete_macro(self, macro: MacroItem) -> None:
        def _do() -> None:
            self.window.config_mgr.config.macros = [
                m for m in self.window.config_mgr.config.macros if m.id != macro.id
            ]
            self.window.config_mgr.save()
            self.rebuild_macros()

        show_confirm_dialog(
            self.window,
            heading=f"Delete Macro '{macro.title}'?",
            body="Removes this saved macro from NuraLink.",
            confirm_label="Delete",
            destructive=True,
            on_confirm=_do,
        )

    def _run_macro(self, macro: MacroItem) -> None:
        self.cmd_entry.set_text(macro.command)
        self.sudo_chk.set_active(macro.use_sudo)
        self._trigger_command(macro.command, macro.use_sudo)

    def _on_run_clicked(self, *_args) -> None:
        cmd = self.cmd_entry.get_text().strip()
        if not cmd:
            return
        self._trigger_command(cmd, self.sudo_chk.get_active())

    def _trigger_command(self, cmd: str, use_sudo: bool) -> None:
        if use_sudo:
            show_sudo_password_dialog(self.window, cmd, lambda pwd: self._execute(cmd, sudo_password=pwd))
        else:
            self._execute(cmd, sudo_password=None)

    def _append_output(self, text: str) -> None:
        buf = self.output_view.get_buffer()
        buf.insert(buf.get_end_iter(), text)

    def _execute(self, cmd: str, *, sudo_password: str | None) -> None:
        self._cancel_event = threading.Event()
        self.run_btn.set_sensitive(False)
        self.stop_btn.set_visible(True)
        prefix = "[sudo] " if sudo_password is not None else ""
        self._append_output(f"\n$ {prefix}{cmd}\n")

        def _worker() -> None:
            perm_denied = False

            def _on_line(line: str, is_err: bool) -> None:
                nonlocal perm_denied
                if is_err and any(
                    k in line.lower() for k in ("operation not permitted", "permission denied")
                ):
                    perm_denied = True
                GLib.idle_add(self._append_output, f"[stderr] {line}" if is_err else line)

            try:
                rc = self.window.ssh.run_streaming(
                    cmd,
                    on_line=_on_line,
                    sudo_password=sudo_password,
                    cancel_event=self._cancel_event,
                )
                GLib.idle_add(self._finish, rc)
                if perm_denied and sudo_password is None:
                    GLib.idle_add(self._prompt_sudo_retry, cmd)
            except Exception as exc:
                GLib.idle_add(self._append_output, f"\n[error] {exc}\n")
                GLib.idle_add(self._finish, 1)

        threading.Thread(target=_worker, daemon=True).start()


    def _prompt_sudo_retry(self, cmd: str) -> None:
        self.sudo_chk.set_active(True)
        show_sudo_password_dialog(
            self.window,
            f"Retry with sudo: {cmd}",
            lambda pwd: self._execute(cmd, sudo_password=pwd),
        )

    def _finish(self, rc: int) -> None:
        self.run_btn.set_sensitive(True)
        self.stop_btn.set_visible(False)
        self._append_output(f"\n--- exited with status {rc} ---\n")

    def _on_stop(self, *_args) -> None:
        if self._cancel_event:
            self._cancel_event.set()

    def _on_open_terminal(self, *_args) -> None:
        ok, err = self.window.ssh.open_external_terminal(
            preferred_terminal=self.window.config_mgr.config.preferred_terminal,
            run_copy_id=False,
        )
        if not ok:
            self.window.show_toast(err)
