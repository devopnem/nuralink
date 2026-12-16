"""View 3: Folder Sync (rsync) with presets, dry-run preview, and live output log."""

from __future__ import annotations

import threading
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from nuralink.core.models import SyncRule
from nuralink.ui.dialogs import SyncRuleDialog, show_confirm_dialog


_DIR_LABELS = {
    "phone_to_pc": "Phone -> PC",
    "pc_to_phone": "PC -> Phone",
    "two_way": "Two-Way (Newest Wins)",
}


class SyncView(Gtk.Box):
    """Manage and execute saved rsync folder synchronization rules."""

    def __init__(self, window: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self._cancel_event: threading.Event | None = None
        self._rule_widgets: list[Gtk.Widget] = []

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(maximum_size=960, margin_top=16, margin_bottom=24, margin_start=18, margin_end=18)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        # Header controls
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="Folder Sync Rules", xalign=0, hexpand=True)
        title.add_css_class("title-2")

        add_btn = Gtk.Button(label="Add Rule")
        add_btn.connect("clicked", self._on_add_rule)

        sync_enabled_btn = Gtk.Button(label="Sync All Enabled")
        sync_enabled_btn.add_css_class("suggested-action")
        sync_enabled_btn.connect("clicked", self._on_sync_all_enabled)

        self.cancel_btn = Gtk.Button(label="Cancel", visible=False)
        self.cancel_btn.add_css_class("destructive-action")
        self.cancel_btn.connect("clicked", self._on_cancel)

        for w in (title, add_btn, sync_enabled_btn, self.cancel_btn):
            top.append(w)
        content.append(top)

        self.rules_group = Adw.PreferencesGroup(
            description="Presets are disabled by default until you review paths and enable them."
        )
        content.append(self.rules_group)

        # Progress + expandable rsync output
        self.progress = Gtk.ProgressBar(show_text=True, text="Idle")
        content.append(self.progress)

        self.log_expander = Adw.ExpanderRow(title="rsync Output Log", subtitle="Expand to inspect live transfer details")
        log_frame = Gtk.ScrolledWindow(min_content_height=180)
        self.log_view = Gtk.TextView(
            editable=False,
            wrap_mode=Gtk.WrapMode.NONE,
            left_margin=10,
            right_margin=10,
            top_margin=8,
            bottom_margin=8,
        )
        self.log_view.add_css_class("monospace-log")
        log_frame.set_child(self.log_view)
        self.log_expander.add_row(log_frame)
        log_group = Adw.PreferencesGroup()
        log_group.add(self.log_expander)
        content.append(log_group)

        clamp.set_child(content)
        scrolled.set_child(clamp)
        self.append(scrolled)

        self.rebuild_rules()

    def rebuild_rules(self) -> None:
        for w in self._rule_widgets:
            self.rules_group.remove(w)
        self._rule_widgets.clear()

        for rule in self.window.config_mgr.config.sync_rules:
            dir_lbl = _DIR_LABELS.get(rule.direction, rule.direction)
            del_tag = " · --delete ON" if rule.delete_extraneous else ""
            row = Adw.ActionRow(
                title=rule.name,
                subtitle=f"{dir_lbl}{del_tag}\nLocal: {rule.local_path}  ↔  Remote: {rule.remote_path}",
            )

            en_sw = Gtk.Switch(valign=Gtk.Align.CENTER, active=rule.enabled, tooltip_text="Enable rule")
            en_sw.connect("notify::active", self._on_toggle_enabled, rule)

            dry_btn = Gtk.Button(label="Dry-Run", valign=Gtk.Align.CENTER, tooltip_text="Preview file changes")
            dry_btn.connect("clicked", lambda _b, r=rule: self._run_single(r, dry_run=True))

            run_btn = Gtk.Button(icon_name="media-playback-start-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Run Sync Now")
            run_btn.add_css_class("flat")
            run_btn.connect("clicked", lambda _b, r=rule: self._confirm_and_run(r))

            edit_btn = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Edit Rule")
            edit_btn.add_css_class("flat")
            edit_btn.connect("clicked", lambda _b, r=rule: self._on_edit_rule(r))

            del_btn = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Delete Rule")
            del_btn.add_css_class("flat")
            del_btn.connect("clicked", lambda _b, r=rule: self._on_delete_rule(r))

            for w in (en_sw, dry_btn, run_btn, edit_btn, del_btn):
                row.add_suffix(w)
            self.rules_group.add(row)
            self._rule_widgets.append(row)

    def _on_toggle_enabled(self, sw: Gtk.Switch, _pspec, rule: SyncRule) -> None:
        rule.enabled = sw.get_active()
        self.window.config_mgr.save()

    def _on_add_rule(self, *_args) -> None:
        def _save(new_rule: SyncRule) -> None:
            self.window.config_mgr.config.sync_rules.append(new_rule)
            self.window.config_mgr.save()
            self.rebuild_rules()

        SyncRuleDialog(None, _save).present(self.window)

    def _on_edit_rule(self, rule: SyncRule) -> None:
        def _save(updated: SyncRule) -> None:
            rules = self.window.config_mgr.config.sync_rules
            for i, r in enumerate(rules):
                if r.id == updated.id:
                    rules[i] = updated
                    break
            self.window.config_mgr.save()
            self.rebuild_rules()

        SyncRuleDialog(rule, _save).present(self.window)

    def _on_delete_rule(self, rule: SyncRule) -> None:
        def _do() -> None:
            self.window.config_mgr.config.sync_rules = [
                r for r in self.window.config_mgr.config.sync_rules if r.id != rule.id
            ]
            self.window.config_mgr.save()
            self.rebuild_rules()

        show_confirm_dialog(
            self.window,
            heading=f"Delete '{rule.name}'?",
            body="Removes this sync rule from NuraLink settings (no files are deleted).",
            confirm_label="Delete",
            destructive=True,
            on_confirm=_do,
        )

    def _confirm_and_run(self, rule: SyncRule) -> None:
        if rule.delete_extraneous:
            show_confirm_dialog(
                self.window,
                heading="Run Sync with --delete?",
                body=f"Rule '{rule.name}' has --delete enabled. Extraneous files in the destination will be permanently removed.",
                confirm_label="Run Sync",
                destructive=True,
                on_confirm=lambda: self._run_single(rule, dry_run=False),
            )
        else:
            self._run_single(rule, dry_run=False)

    def _append_log(self, text: str) -> None:
        buf = self.log_view.get_buffer()
        buf.insert(buf.get_end_iter(), text)

    def _run_single(self, rule: SyncRule, *, dry_run: bool) -> None:
        self._cancel_event = threading.Event()
        self.cancel_btn.set_visible(True)
        self.log_expander.set_expanded(True)
        mode = "Dry-Run Preview" if dry_run else "Syncing"
        self.progress.set_text(f"{mode}: {rule.name}")
        self.progress.set_fraction(0.05)
        self.log_view.get_buffer().set_text(f"--- {mode}: {rule.name} ---\n")

        def _worker() -> None:
            res = self.window.rsync.run_rule(
                rule,
                dry_run=dry_run,
                on_line=lambda line: GLib.idle_add(self._append_log, line),
                on_progress=lambda frac: GLib.idle_add(self.progress.set_fraction, frac),
                cancel_event=self._cancel_event,
            )
            GLib.idle_add(self._finish_run, rule.name, dry_run, res.ok)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_sync_all_enabled(self, *_args) -> None:
        enabled = [r for r in self.window.config_mgr.config.sync_rules if r.enabled]
        if not enabled:
            self.window.show_toast("No sync rules are enabled.")
            return
        self._cancel_event = threading.Event()
        self.cancel_btn.set_visible(True)
        self.log_expander.set_expanded(True)
        self.log_view.get_buffer().set_text("=== Running all enabled sync rules ===\n")

        def _worker() -> None:
            all_ok = True
            for idx, rule in enumerate(enabled, start=1):
                if self._cancel_event and self._cancel_event.is_set():
                    break
                GLib.idle_add(self.progress.set_text, f"[{idx}/{len(enabled)}] {rule.name}")
                GLib.idle_add(self._append_log, f"\n--- {rule.name} ---\n")
                res = self.window.rsync.run_rule(
                    rule,
                    dry_run=False,
                    on_line=lambda line: GLib.idle_add(self._append_log, line),
                    on_progress=lambda frac: GLib.idle_add(self.progress.set_fraction, frac),
                    cancel_event=self._cancel_event,
                )
                if not res.ok:
                    all_ok = False
            GLib.idle_add(self._finish_run, "All enabled rules", False, all_ok)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_run(self, label: str, dry_run: bool, ok: bool) -> None:
        self.cancel_btn.set_visible(False)
        self.progress.set_fraction(1.0 if ok else 0.0)
        status = "Preview complete" if dry_run else ("Sync complete" if ok else "Sync finished with errors")
        self.progress.set_text(f"{status}: {label}")
        self.window.show_toast(f"{status}: {label}")

    def _on_cancel(self, *_args) -> None:
        if self._cancel_event:
            self._cancel_event.set()
            self.window.show_toast("Cancelling rsync transfer...")
