"""Libadwaita dialogs for NuraLink (Preferences, Sudo, Confirm, USSD, Editors)."""

from __future__ import annotations

import uuid
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from nuralink.config import ConfigManager
from nuralink.core.models import (
    ConnectionProfile,
    Contact,
    ContactEmail,
    ContactPhone,
    MacroItem,
    SyncRule,
)


def show_confirm_dialog(
    parent: Gtk.Widget,
    heading: str,
    body: str,
    confirm_label: str = "Confirm",
    *,
    destructive: bool = False,
    on_confirm: Callable[[], None] | None = None,
) -> None:
    """Present an Adw.AlertDialog confirmation prompt."""
    dlg = Adw.AlertDialog(heading=heading, body=body)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("confirm", confirm_label)
    dlg.set_default_response("cancel" if destructive else "confirm")
    dlg.set_close_response("cancel")
    if destructive:
        dlg.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
    else:
        dlg.set_response_appearance("confirm", Adw.ResponseAppearance.SUGGESTED)

    def _on_resp(_d: Adw.AlertDialog, response: str) -> None:
        if response == "confirm" and on_confirm:
            on_confirm()

    dlg.connect("response", _on_resp)
    dlg.present(parent)


def show_sudo_password_dialog(
    parent: Gtk.Widget,
    command_summary: str,
    on_password: Callable[[str], None],
) -> None:
    """Prompt securely for sudo password via Adw.PasswordEntryRow (never saved on disk)."""
    dlg = Adw.Dialog(title="Administrator Authentication", content_width=400)
    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)

    cancel_btn = Gtk.Button(label="Cancel")
    cancel_btn.connect("clicked", lambda *_: dlg.close())
    header.pack_start(cancel_btn)

    auth_btn = Gtk.Button(label="Authenticate")
    auth_btn.add_css_class("suggested-action")
    header.pack_end(auth_btn)
    toolbar.add_top_bar(header)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=16, margin_bottom=20, margin_start=18, margin_end=18)
    desc = Gtk.Label(
        label=f"Enter the remote sudo password for:\n{command_summary}\n\nPasswords are piped directly to sudo -S and never stored on disk.",
        wrap=True,
        xalign=0,
    )
    desc.add_css_class("dim-label")
    box.append(desc)

    group = Adw.PreferencesGroup()
    pw_row = Adw.PasswordEntryRow(title="Remote sudo password")
    group.add(pw_row)
    box.append(group)

    def _submit(*_args) -> None:
        pwd = pw_row.get_text()
        if not pwd:
            return
        dlg.close()
        on_password(pwd)

    auth_btn.connect("clicked", _submit)
    pw_row.connect("entry-activated", _submit)

    toolbar.set_content(box)
    dlg.set_child(toolbar)
    dlg.present(parent)
    pw_row.grab_focus()


def show_open_url_dialog(parent: Gtk.Widget, on_submit: Callable[[str], None]) -> None:
    """Prompt for a URL to open on the phone via xdg-open."""
    dlg = Adw.Dialog(title="Open URL on Phone", content_width=420)
    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)

    cancel_btn = Gtk.Button(label="Cancel")
    cancel_btn.connect("clicked", lambda *_: dlg.close())
    header.pack_start(cancel_btn)

    open_btn = Gtk.Button(label="Open")
    open_btn.add_css_class("suggested-action")
    header.pack_end(open_btn)
    toolbar.add_top_bar(header)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=16, margin_bottom=20, margin_start=18, margin_end=18)
    group = Adw.PreferencesGroup(description="Opens the link in the phone's default browser.")
    url_row = Adw.EntryRow(title="URL (https://...)")
    group.add(url_row)
    box.append(group)

    def _go(*_args) -> None:
        url = url_row.get_text().strip()
        if not url:
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        dlg.close()
        on_submit(url)

    open_btn.connect("clicked", _go)
    url_row.connect("entry-activated", _go)
    toolbar.set_content(box)
    dlg.set_child(toolbar)
    dlg.present(parent)
    url_row.grab_focus()


class UssdDialog(Adw.Dialog):
    """Interactive USSD runner dialog for carrier balance/data checks."""

    def __init__(self, run_ussd_cb: Callable[[str, Callable[[str, str | None], None]], None]) -> None:
        super().__init__(title="USSD Runner", content_width=440, content_height=340)
        self._run_ussd_cb = run_ussd_cb

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=14, margin_bottom=16, margin_start=16, margin_end=16)

        group = Adw.PreferencesGroup(description="Send a 3GPP USSD code via ModemManager (e.g. *222#, *100#).")
        self.code_row = Adw.EntryRow(title="USSD Code")
        self.code_row.connect("entry-activated", self._on_send)
        send_btn = Gtk.Button(label="Send", valign=Gtk.Align.CENTER)
        send_btn.add_css_class("suggested-action")
        send_btn.connect("clicked", self._on_send)
        self.code_row.add_suffix(send_btn)
        group.add(self.code_row)
        box.append(group)

        self.spinner = Gtk.Spinner(halign=Gtk.Align.CENTER)
        box.append(self.spinner)

        scrolled = Gtk.ScrolledWindow(vexpand=True, min_content_height=140)
        scrolled.add_css_class("card")
        self.output_view = Gtk.TextView(
            editable=False,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            left_margin=12,
            right_margin=12,
            top_margin=10,
            bottom_margin=10,
        )
        self.output_view.add_css_class("monospace")
        scrolled.set_child(self.output_view)
        box.append(scrolled)

        toolbar.set_content(box)
        self.set_child(toolbar)

    def _on_send(self, *_args) -> None:
        code = self.code_row.get_text().strip()
        if not code:
            return
        self.spinner.start()
        self.output_view.get_buffer().set_text(f"Sending {code}...")

        def _done(result: str, err: str | None) -> None:
            self.spinner.stop()
            if err:
                self.output_view.get_buffer().set_text(f"Error: {err}")
            else:
                self.output_view.get_buffer().set_text(result or "(Empty carrier response)")

        self._run_ussd_cb(code, _done)


class ContactEditorDialog(Adw.Dialog):
    """Add or edit a contact (Full Name, multiple Phones, multiple Emails, Notes)."""

    def __init__(
        self,
        contact: Contact | None,
        on_save: Callable[[Contact], None],
    ) -> None:
        is_new = contact is None
        super().__init__(
            title="New Contact" if is_new else "Edit Contact",
            content_width=460,
            content_height=540,
        )
        self._contact = contact
        self._on_save = on_save
        self._phone_rows: list[tuple[Gtk.Entry, Gtk.DropDown, Gtk.Box]] = []
        self._email_rows: list[tuple[Gtk.Entry, Gtk.DropDown, Gtk.Box]] = []

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_btn)

        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self._handle_save)
        header.pack_end(save_btn)
        toolbar.add_top_bar(header)

        scrolled = Gtk.ScrolledWindow(vexpand=True)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_top=14, margin_bottom=20, margin_start=16, margin_end=16)

        name_group = Adw.PreferencesGroup(title="Identity")
        self.name_row = Adw.EntryRow(title="Full Name")
        if contact:
            self.name_row.set_text(contact.full_name)
        name_group.add(self.name_row)
        body.append(name_group)

        # Phones
        phone_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        phone_lbl = Gtk.Label(label="Phone Numbers", xalign=0, hexpand=True)
        phone_lbl.add_css_class("heading")
        add_phone_btn = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add Phone")
        add_phone_btn.add_css_class("flat")
        add_phone_btn.connect("clicked", lambda *_: self._add_phone_row("", "CELL"))
        phone_header.append(phone_lbl)
        phone_header.append(add_phone_btn)
        body.append(phone_header)

        self.phones_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.append(self.phones_box)

        # Emails
        email_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        email_lbl = Gtk.Label(label="Email Addresses", xalign=0, hexpand=True)
        email_lbl.add_css_class("heading")
        add_email_btn = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add Email")
        add_email_btn.add_css_class("flat")
        add_email_btn.connect("clicked", lambda *_: self._add_email_row("", "HOME"))
        email_header.append(email_lbl)
        email_header.append(add_email_btn)
        body.append(email_header)

        self.emails_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        body.append(self.emails_box)

        # Notes
        note_lbl = Gtk.Label(label="Notes", xalign=0)
        note_lbl.add_css_class("heading")
        body.append(note_lbl)

        note_frame = Gtk.ScrolledWindow(min_content_height=80)
        note_frame.add_css_class("card")
        self.note_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=10, right_margin=10, top_margin=8, bottom_margin=8)
        if contact and contact.note:
            self.note_view.get_buffer().set_text(contact.note)
        note_frame.set_child(self.note_view)
        body.append(note_frame)

        if contact and contact.phones:
            for p in contact.phones:
                self._add_phone_row(p.number, p.label)
        else:
            self._add_phone_row("", "CELL")

        if contact and contact.emails:
            for e in contact.emails:
                self._add_email_row(e.address, e.label)

        scrolled.set_child(body)
        toolbar.set_content(scrolled)
        self.set_child(toolbar)

    def _add_phone_row(self, number: str, label: str) -> None:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        labels = ["CELL", "HOME", "WORK", "OTHER"]
        dd = Gtk.DropDown.new_from_strings(labels)
        if label.upper() in labels:
            dd.set_selected(labels.index(label.upper()))
        entry = Gtk.Entry(placeholder_text="+213...", hexpand=True)
        entry.set_text(number)
        rm = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove")
        rm.add_css_class("flat")

        def _rm(*_a) -> None:
            self.phones_box.remove(row)
            self._phone_rows = [t for t in self._phone_rows if t[2] is not row]

        rm.connect("clicked", _rm)
        row.append(dd)
        row.append(entry)
        row.append(rm)
        self.phones_box.append(row)
        self._phone_rows.append((entry, dd, row))

    def _add_email_row(self, address: str, label: str) -> None:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        labels = ["HOME", "WORK", "OTHER"]
        dd = Gtk.DropDown.new_from_strings(labels)
        if label.upper() in labels:
            dd.set_selected(labels.index(label.upper()))
        entry = Gtk.Entry(placeholder_text="name@example.com", hexpand=True)
        entry.set_text(address)
        rm = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove")
        rm.add_css_class("flat")

        def _rm(*_a) -> None:
            self.emails_box.remove(row)
            self._email_rows = [t for t in self._email_rows if t[2] is not row]

        rm.connect("clicked", _rm)
        row.append(dd)
        row.append(entry)
        row.append(rm)
        self.emails_box.append(row)
        self._email_rows.append((entry, dd, row))

    def _handle_save(self, *_args) -> None:
        full_name = self.name_row.get_text().strip()
        if not full_name:
            return
        phone_labels = ["CELL", "HOME", "WORK", "OTHER"]
        email_labels = ["HOME", "WORK", "OTHER"]
        phones = [
            ContactPhone(number=e.get_text().strip(), label=phone_labels[dd.get_selected()])
            for e, dd, _ in self._phone_rows
            if e.get_text().strip()
        ]
        emails = [
            ContactEmail(address=e.get_text().strip(), label=email_labels[dd.get_selected()])
            for e, dd, _ in self._email_rows
            if e.get_text().strip()
        ]
        buf = self.note_view.get_buffer()
        note = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
        uid = self._contact.uid if self._contact else f"new-{uuid.uuid4().hex[:10]}"
        updated = Contact(uid=uid, full_name=full_name, phones=phones, emails=emails, note=note)
        self.close()
        self._on_save(updated)


class SyncRuleDialog(Adw.Dialog):
    """Create or edit a folder synchronization rule."""

    _DIRECTIONS = [("phone_to_pc", "Phone -> PC"), ("pc_to_phone", "PC -> Phone"), ("two_way", "Two-Way (Newest Wins)")]

    def __init__(self, rule: SyncRule | None, on_save: Callable[[SyncRule], None]) -> None:
        super().__init__(title="Sync Rule" if rule else "New Sync Rule", content_width=460, content_height=460)
        self._rule = rule
        self._on_save = on_save

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_btn)

        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self._save)
        header.pack_end(save_btn)
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=14, margin_bottom=20, margin_start=16, margin_end=16)
        group = Adw.PreferencesGroup()

        self.name_row = Adw.EntryRow(title="Rule Name")
        self.local_row = Adw.EntryRow(title="Local Folder (Desktop)")
        self.remote_row = Adw.EntryRow(title="Remote Folder (Phone)")
        self.excludes_row = Adw.EntryRow(title="Exclude Patterns (comma-separated)")

        self.dir_row = Adw.ComboRow(title="Direction")
        self.dir_row.set_model(Gtk.StringList.new([lbl for _, lbl in self._DIRECTIONS]))

        self.delete_row = Adw.SwitchRow(
            title="Delete extraneous files (--delete)",
            subtitle="Warning: Removes files in destination not present in source. Ignored for Two-Way sync.",
        )
        self.enabled_row = Adw.SwitchRow(title="Rule Enabled")

        if rule:
            self.name_row.set_text(rule.name)
            self.local_row.set_text(rule.local_path)
            self.remote_row.set_text(rule.remote_path)
            self.excludes_row.set_text(", ".join(rule.excludes))
            for idx, (key, _) in enumerate(self._DIRECTIONS):
                if key == rule.direction:
                    self.dir_row.set_selected(idx)
                    break
            self.delete_row.set_active(rule.delete_extraneous)
            self.enabled_row.set_active(rule.enabled)
        else:
            self.enabled_row.set_active(True)

        for row in (self.name_row, self.local_row, self.remote_row, self.dir_row, self.excludes_row, self.delete_row, self.enabled_row):
            group.add(row)
        box.append(group)

        toolbar.set_content(box)
        self.set_child(toolbar)

    def _save(self, *_args) -> None:
        name = self.name_row.get_text().strip()
        local_p = self.local_row.get_text().strip()
        remote_p = self.remote_row.get_text().strip()
        if not name or not local_p or not remote_p:
            return
        direction = self._DIRECTIONS[self.dir_row.get_selected()][0]
        excludes = [x.strip() for x in self.excludes_row.get_text().split(",") if x.strip()]
        result = SyncRule(
            id=self._rule.id if self._rule else f"rule-{uuid.uuid4().hex[:8]}",
            name=name,
            local_path=local_p,
            remote_path=remote_p,
            direction=direction,
            excludes=excludes,
            delete_extraneous=self.delete_row.get_active() and direction != "two_way",
            enabled=self.enabled_row.get_active(),
        )
        self.close()
        self._on_save(result)


class MacroEditorDialog(Adw.Dialog):
    """Create or edit a reusable shell command macro."""

    def __init__(self, macro: MacroItem | None, on_save: Callable[[MacroItem], None]) -> None:
        super().__init__(title="Edit Macro" if macro else "New Macro", content_width=440)
        self._macro = macro
        self._on_save = on_save

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_btn)

        save_btn = Gtk.Button(label="Save")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self._save)
        header.pack_end(save_btn)
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=14, margin_bottom=20, margin_start=16, margin_end=16)
        group = Adw.PreferencesGroup()
        self.title_row = Adw.EntryRow(title="Title")
        self.cmd_row = Adw.EntryRow(title="Shell Command")
        self.desc_row = Adw.EntryRow(title="Description")
        self.sudo_row = Adw.SwitchRow(title="Run with sudo", subtitle="Prompts for remote password via sudo -S")

        if macro:
            self.title_row.set_text(macro.title)
            self.cmd_row.set_text(macro.command)
            self.desc_row.set_text(macro.description)
            self.sudo_row.set_active(macro.use_sudo)

        for r in (self.title_row, self.cmd_row, self.desc_row, self.sudo_row):
            group.add(r)
        box.append(group)
        toolbar.set_content(box)
        self.set_child(toolbar)

    def _save(self, *_args) -> None:
        title = self.title_row.get_text().strip()
        cmd = self.cmd_row.get_text().strip()
        if not title or not cmd:
            return
        item = MacroItem(
            id=self._macro.id if self._macro else f"macro-{uuid.uuid4().hex[:8]}",
            title=title,
            command=cmd,
            use_sudo=self.sudo_row.get_active(),
            description=self.desc_row.get_text().strip(),
        )
        self.close()
        self._on_save(item)


class PreferencesDialog(Adw.PreferencesDialog):
    """Native Libadwaita Preferences dialog for connection profiles and app settings."""

    def __init__(
        self,
        config_mgr: ConfigManager,
        on_changed: Callable[[], None],
        on_setup_ssh_key: Callable[[], None],
    ) -> None:
        super().__init__(title="Preferences")
        self.config_mgr = config_mgr
        self.on_changed = on_changed
        self.on_setup_ssh_key = on_setup_ssh_key

        # Page 1: Connection Profiles
        conn_page = Adw.PreferencesPage(title="Connection", icon_name="network-wired-symbolic")
        self.profiles_group = Adw.PreferencesGroup(
            title="SSH Connection Profiles",
            description="Configure USB networking (172.16.42.1) or Wi-Fi IP profiles.",
        )
        conn_page.add(self.profiles_group)
        self._profile_rows: list[Gtk.Widget] = []
        self._rebuild_profiles()

        add_group = Adw.PreferencesGroup(title="Add Profile")
        self.new_name = Adw.EntryRow(title="Profile Name (e.g. Home Wi-Fi)")
        self.new_host = Adw.EntryRow(title="Host / IP Address")
        self.new_user = Adw.EntryRow(title="Username")
        self.new_user.set_text("user")
        self.new_port = Adw.EntryRow(title="SSH Port")
        self.new_port.set_text("22")
        add_btn_row = Adw.ActionRow(title="Save New Profile")
        add_btn = Gtk.Button(label="Add", valign=Gtk.Align.CENTER)
        add_btn.add_css_class("suggested-action")
        add_btn.connect("clicked", self._on_add_profile)
        add_btn_row.add_suffix(add_btn)
        for r in (self.new_name, self.new_host, self.new_user, self.new_port, add_btn_row):
            add_group.add(r)
        conn_page.add(add_group)

        key_group = Adw.PreferencesGroup(title="SSH Key Authentication")
        key_row = Adw.ActionRow(
            title="Setup SSH Key (ssh-copy-id)",
            subtitle="Copies your desktop public key to the active profile so BatchMode works seamlessly.",
        )
        key_btn = Gtk.Button(label="Run ssh-copy-id", valign=Gtk.Align.CENTER)
        key_btn.connect("clicked", lambda *_: self.on_setup_ssh_key())
        key_row.add_suffix(key_btn)
        key_group.add(key_row)
        conn_page.add(key_group)
        self.add(conn_page)

        # Page 2: General & Paths
        gen_page = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
        paths_group = Adw.PreferencesGroup(title="Screenshots & Telemetry")

        ss_dir_row = Adw.EntryRow(title="Local Screenshots Folder")
        ss_dir_row.set_text(config_mgr.config.screenshots_local_dir)
        ss_dir_row.connect("changed", self._on_ss_dir_changed)

        auto_copy_row = Adw.SwitchRow(
            title="Auto-copy captured screenshots",
            subtitle="Copy newly captured screenshots to desktop clipboard automatically",
        )
        auto_copy_row.set_active(config_mgr.config.screenshot_auto_copy)
        auto_copy_row.connect("notify::active", self._on_auto_copy_toggled)

        auto_ref_row = Adw.SwitchRow(
            title="Dashboard Auto-Refresh",
            subtitle="Periodically poll battery, CPU, memory, and modem telemetry",
        )
        auto_ref_row.set_active(config_mgr.config.dashboard_auto_refresh)
        auto_ref_row.connect("notify::active", self._on_auto_refresh_toggled)

        interval_row = Adw.SpinRow.new_with_range(3, 60, 1)
        interval_row.set_title("Refresh Interval (seconds)")
        interval_row.set_value(config_mgr.config.dashboard_refresh_seconds)
        interval_row.connect("notify::value", self._on_interval_changed)

        font_row = Adw.SpinRow.new_with_range(80, 160, 5)
        font_row.set_title("App Font Size (%)")
        font_row.set_subtitle("Adjust text scaling across NuraLink (Ctrl+ / Ctrl- / Ctrl+0)")
        font_row.set_value(config_mgr.config.ui_font_scale)
        font_row.connect("notify::value", self._on_font_scale_changed)

        term_row = Adw.EntryRow(title="Preferred Terminal (optional, e.g. kgx)")
        term_row.set_text(config_mgr.config.preferred_terminal)
        term_row.connect("changed", self._on_term_changed)

        for r in (font_row, ss_dir_row, auto_copy_row, auto_ref_row, interval_row, term_row):
            paths_group.add(r)
        gen_page.add(paths_group)
        self.add(gen_page)

    def _rebuild_profiles(self) -> None:
        for w in self._profile_rows:
            self.profiles_group.remove(w)
        self._profile_rows.clear()

        for prof in self.config_mgr.config.profiles:
            row = Adw.ActionRow(
                title=prof.name,
                subtitle=f"{prof.user}@{prof.host}:{prof.port}",
            )
            if len(self.config_mgr.config.profiles) > 1:
                del_btn = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Delete Profile")
                del_btn.add_css_class("flat")
                del_btn.connect("clicked", lambda _b, pid=prof.id: self._delete_profile(pid))
                row.add_suffix(del_btn)
            self.profiles_group.add(row)
            self._profile_rows.append(row)

    def _on_add_profile(self, *_args) -> None:
        name = self.new_name.get_text().strip()
        host = self.new_host.get_text().strip()
        user = self.new_user.get_text().strip() or "user"
        port_s = self.new_port.get_text().strip()
        port = int(port_s) if port_s.isdigit() else 22
        if not name or not host:
            return
        prof = ConnectionProfile(
            id=f"prof-{uuid.uuid4().hex[:8]}",
            name=name,
            host=host,
            user=user,
            port=port,
        )
        self.config_mgr.config.profiles.append(prof)
        self.config_mgr.save()
        self.new_name.set_text("")
        self.new_host.set_text("")
        self._rebuild_profiles()
        self.on_changed()

    def _delete_profile(self, pid: str) -> None:
        self.config_mgr.config.profiles = [p for p in self.config_mgr.config.profiles if p.id != pid]
        if self.config_mgr.config.active_profile_id == pid and self.config_mgr.config.profiles:
            self.config_mgr.config.active_profile_id = self.config_mgr.config.profiles[0].id
        self.config_mgr.save()
        self._rebuild_profiles()
        self.on_changed()

    def _on_ss_dir_changed(self, row: Adw.EntryRow) -> None:
        self.config_mgr.config.screenshots_local_dir = row.get_text().strip()
        self.config_mgr.save()

    def _on_auto_copy_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        self.config_mgr.config.screenshot_auto_copy = row.get_active()
        self.config_mgr.save()

    def _on_auto_refresh_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        self.config_mgr.config.dashboard_auto_refresh = row.get_active()
        self.config_mgr.save()
        self.on_changed()

    def _on_interval_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self.config_mgr.config.dashboard_refresh_seconds = int(row.get_value())
        self.config_mgr.save()
        self.on_changed()

    def _on_term_changed(self, row: Adw.EntryRow) -> None:
        self.config_mgr.config.preferred_terminal = row.get_text().strip()
        self.config_mgr.save()

    def _on_font_scale_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self.config_mgr.config.ui_font_scale = int(row.get_value())
        self.config_mgr.save()
        self.on_changed()
