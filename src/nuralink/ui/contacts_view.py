"""View 4: Contacts Editor with virtualized Gtk.ListView (2,000+ contacts) and safe EDS integration."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk  # noqa: E402

from nuralink.core.models import Contact, ContactPhone
from nuralink.ui.dialogs import ContactEditorDialog, show_confirm_dialog


class ContactRowObject(GObject.Object):
    """Lightweight GObject wrapper for virtualized Gio.ListStore items."""

    def __init__(self, contact: Contact) -> None:
        super().__init__()
        self.contact = contact


class ContactsView(Gtk.Box):
    """Virtualized contacts browser/editor with .vcf import/export and duplicate detector."""

    def __init__(self, window: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self._eds_write_available = True
        self._selected_contact: Contact | None = None
        self._search_text = ""

        # Fallback warning banner when EDS GI write bindings are missing on the phone
        self.fallback_banner = Adw.Banner(
            title="Read-only SQLite snapshot mode: EDS Python GI bindings not found on phone. Export/import .vcf still supported.",
            revealed=False,
        )
        self.append(self.fallback_banner)

        # Toolbar
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=10, margin_bottom=8, margin_start=14, margin_end=14)
        self.search_entry = Gtk.SearchEntry(placeholder_text="Search name, phone, or email...", hexpand=True)
        self.search_entry.connect("search-changed", self._on_search_changed)

        self.add_btn = Gtk.Button(label="New Contact")
        self.add_btn.add_css_class("suggested-action")
        self.add_btn.connect("clicked", lambda *_: self.open_editor(None))

        imp_btn = Gtk.Button(label="Import .vcf")
        imp_btn.connect("clicked", self._on_import_vcf)

        exp_btn = Gtk.Button(label="Export .vcf")
        exp_btn.connect("clicked", self._on_export_vcf)

        dup_btn = Gtk.Button(label="Duplicates")
        dup_btn.connect("clicked", self._on_find_duplicates)

        ref_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh Contacts")
        ref_btn.connect("clicked", lambda *_: self.refresh())

        for w in (self.search_entry, self.add_btn, imp_btn, exp_btn, dup_btn, ref_btn):
            bar.append(w)
        self.append(bar)

        # Split pane: Virtualized ListView (left) + Contact Detail (right)
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, vexpand=True, hexpand=True, position=360)

        self.store = Gio.ListStore.new(ContactRowObject)
        self.custom_filter = Gtk.CustomFilter.new(self._filter_func)
        self.filter_model = Gtk.FilterListModel.new(self.store, self.custom_filter)
        self.selection = Gtk.SingleSelection.new(self.filter_model)
        self.selection.connect("selection-changed", self._on_selection_changed)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_factory_setup)
        factory.connect("bind", self._on_factory_bind)

        self.list_view = Gtk.ListView.new(self.selection, factory)
        self.list_view.add_css_class("navigation-sidebar")

        left_scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=False)
        left_scroll.set_child(self.list_view)
        paned.set_start_child(left_scroll)

        # Detail panel
        right_scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=18, margin_start=20, margin_end=20)
        self.detail_placeholder = Adw.StatusPage(
            icon_name="avatar-default-symbolic",
            title="Select a Contact",
            description="Choose a contact from the list to view, edit, or message.",
        )
        self.detail_box.append(self.detail_placeholder)
        right_scroll.set_child(self.detail_box)
        paned.set_end_child(right_scroll)

        self.append(paned)

    def _on_factory_setup(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
        name_lbl = Gtk.Label(xalign=0, ellipsize=3)
        name_lbl.add_css_class("heading")
        sub_lbl = Gtk.Label(xalign=0, ellipsize=3)
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("caption")
        box.append(name_lbl)
        box.append(sub_lbl)
        list_item.set_child(box)

    def _on_factory_bind(self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem) -> None:
        obj: ContactRowObject = list_item.get_item()
        box: Gtk.Box = list_item.get_child()
        name_lbl: Gtk.Label = box.get_first_child()
        sub_lbl: Gtk.Label = name_lbl.get_next_sibling()
        c = obj.contact
        name_lbl.set_text(c.full_name)
        sub = c.primary_phone or (c.emails[0].address if c.emails else "No phone or email")
        sub_lbl.set_text(sub)

    def _filter_func(self, item: ContactRowObject) -> bool:
        if not self._search_text:
            return True
        return self._search_text in item.contact.search_blob

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._search_text = entry.get_text().strip().lower()
        self.custom_filter.changed(Gtk.FilterChange.DIFFERENT)

    def refresh(self) -> None:
        def _worker() -> None:
            try:
                contacts, eds_ok, _src = self.window.bridge.list_contacts()
                GLib.idle_add(self._apply_contacts, contacts, eds_ok)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Contacts error: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_contacts(self, contacts: list[Contact], eds_ok: bool) -> None:
        self._eds_write_available = eds_ok
        self.fallback_banner.set_revealed(not eds_ok)
        self.store.splice(0, self.store.get_n_items(), [ContactRowObject(c) for c in contacts])
        if contacts:
            self.selection.set_selected(0)
            self._render_detail(contacts[0])

    def _on_selection_changed(self, _sel, _pos, _n) -> None:
        item = self.selection.get_selected_item()
        if isinstance(item, ContactRowObject):
            self._render_detail(item.contact)

    def _render_detail(self, contact: Contact) -> None:
        self._selected_contact = contact
        while (child := self.detail_box.get_first_child()) is not None:
            self.detail_box.remove(child)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        avatar = Adw.Avatar(size=54, text=contact.full_name, show_initials=True)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
        name_lbl = Gtk.Label(label=contact.full_name, xalign=0, selectable=True)
        name_lbl.add_css_class("title-2")
        uid_lbl = Gtk.Label(label=f"{len(contact.phones)} phone(s) · {len(contact.emails)} email(s)", xalign=0)
        uid_lbl.add_css_class("dim-label")
        title_box.append(name_lbl)
        title_box.append(uid_lbl)

        edit_btn = Gtk.Button(label="Edit", valign=Gtk.Align.CENTER)
        edit_btn.connect("clicked", lambda *_: self.open_editor(contact))
        del_btn = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Delete Contact")
        del_btn.add_css_class("destructive-action")
        del_btn.connect("clicked", lambda *_: self._confirm_delete(contact))

        header.append(avatar)
        header.append(title_box)
        header.append(edit_btn)
        header.append(del_btn)
        self.detail_box.append(header)

        if contact.phones:
            pg = Adw.PreferencesGroup(title="Phone Numbers")
            for p in contact.phones:
                row = Adw.ActionRow(title=p.number, subtitle=p.label)
                sms_btn = Gtk.Button(icon_name="mail-send-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Send SMS")
                sms_btn.add_css_class("flat")
                sms_btn.connect("clicked", lambda _b, num=p.number: self.window.open_sms_for_number(num))
                dial_btn = Gtk.Button(icon_name="call-start-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Dial on Phone")
                dial_btn.add_css_class("flat")
                dial_btn.connect("clicked", lambda _b, num=p.number: self._dial(num))
                row.add_suffix(sms_btn)
                row.add_suffix(dial_btn)
                pg.add(row)
            self.detail_box.append(pg)

        if contact.emails:
            eg = Adw.PreferencesGroup(title="Email Addresses")
            for e in contact.emails:
                eg.add(Adw.ActionRow(title=e.address, subtitle=e.label))
            self.detail_box.append(eg)

        if contact.note:
            ng = Adw.PreferencesGroup(title="Notes")
            note_lbl = Gtk.Label(label=contact.note, xalign=0, wrap=True, selectable=True, margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)
            ng.add(note_lbl)
            self.detail_box.append(ng)

    def _dial(self, number: str) -> None:
        def _worker() -> None:
            try:
                self.window.bridge.dial_number(number)
                GLib.idle_add(self.window.show_toast, f"Dialing {number} on phone...")
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Dial failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def open_editor(self, contact: Contact | None, *, prefill_number: str = "") -> None:
        target = contact
        if target is None and prefill_number:
            target = Contact(uid="new-prefill", full_name="", phones=[ContactPhone(number=prefill_number, label="CELL")])

        def _save(updated: Contact) -> None:
            def _worker() -> None:
                try:
                    self.window.bridge.save_contact(updated)
                    GLib.idle_add(self.window.show_toast, f"Saved {updated.full_name} (backup created)")
                    GLib.idle_add(self.refresh)
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"Save failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        ContactEditorDialog(target, _save).present(self.window)

    def _confirm_delete(self, contact: Contact) -> None:
        show_confirm_dialog(
            self.window,
            heading=f"Delete {contact.full_name}?",
            body="A timestamped backup of contacts.db will be created before deleting.",
            confirm_label="Delete",
            destructive=True,
            on_confirm=lambda: self._do_delete(contact),
        )

    def _do_delete(self, contact: Contact) -> None:
        def _worker() -> None:
            try:
                self.window.bridge.delete_contact(contact.uid)
                GLib.idle_add(self.window.show_toast, f"Deleted {contact.full_name}")
                GLib.idle_add(self.refresh)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Delete failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_export_vcf(self, *_args) -> None:
        dlg = Gtk.FileDialog(title="Export Contacts (.vcf)", initial_name="nura-contacts.vcf")

        def _chosen(_d, res) -> None:
            try:
                gfile = dlg.save_finish(res)
            except Exception:
                return
            dest = Path(gfile.get_path())

            def _worker() -> None:
                try:
                    vcf = self.window.bridge.export_contacts_vcf()
                    dest.write_text(vcf, encoding="utf-8")
                    GLib.idle_add(self.window.show_toast, f"Exported contacts to {dest.name}")
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"Export failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        dlg.save(self.window, None, _chosen)

    def _on_import_vcf(self, *_args) -> None:
        dlg = Gtk.FileDialog(title="Import Contacts (.vcf)")

        def _chosen(_d, res) -> None:
            try:
                gfile = dlg.open_finish(res)
            except Exception:
                return
            src = Path(gfile.get_path())

            def _worker() -> None:
                try:
                    vcf = src.read_text(encoding="utf-8", errors="replace")
                    info = self.window.bridge.import_contacts_vcf(vcf)
                    GLib.idle_add(self.window.show_toast, f"Imported {info.get('imported', 0)} contact(s)")
                    GLib.idle_add(self.refresh)
                except Exception as exc:
                    GLib.idle_add(self.window.show_toast, f"Import failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        dlg.open(self.window, None, _chosen)

    def _on_find_duplicates(self, *_args) -> None:
        def _worker() -> None:
            try:
                dups = self.window.bridge.find_duplicate_contacts()
                GLib.idle_add(self._show_duplicates_dialog, dups)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Duplicate scan failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _show_duplicates_dialog(self, dups: list[dict[str, Any]]) -> None:
        dlg = Adw.Dialog(title="Duplicate Phone Numbers", content_width=540, content_height=460)
        tv = Adw.ToolbarView()
        hdr = Adw.HeaderBar()
        tv.add_top_bar(hdr)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=14, margin_bottom=16, margin_start=16, margin_end=16)

        if not dups:
            box.append(Adw.StatusPage(icon_name="emblem-ok-symbolic", title="No Duplicates Found", description="Every phone number maps to a unique contact."))
        else:
            if len(dups) > 1:
                merge_all_btn = Gtk.Button(label="Merge All")
                merge_all_btn.add_css_class("suggested-action")
                merge_all_btn.connect("clicked", lambda *_: self._confirm_merge_all(dups, dlg))
                hdr.pack_end(merge_all_btn)

            grp = Adw.PreferencesGroup(
                title=f"{len(dups)} Duplicate Number Group(s)",
                description="Merging combines all phones, emails, and notes into the primary contact and deletes duplicates (with automatic backup).",
            )
            for group in dups:
                entries = group.get("entries", [])
                uids = list(dict.fromkeys(str(e["uid"]) for e in entries if e.get("uid")))
                names = ", ".join(f"{e['full_name']} ({e['number']})" for e in entries)
                row = Adw.ActionRow(title=f"Match: {group.get('key', '')}", subtitle=names)
                if len(uids) >= 2:
                    m_btn = Gtk.Button(label="Merge", valign=Gtk.Align.CENTER)
                    m_btn.add_css_class("suggested-action")
                    m_btn.connect("clicked", lambda _b, u=uids, r=row, g=grp: self._merge_single_group(u, r, g))
                    row.add_suffix(m_btn)
                grp.add(row)
            box.append(grp)

        scroll.set_child(box)
        tv.set_content(scroll)
        dlg.set_child(tv)
        dlg.present(self.window)

    def _merge_single_group(self, uids: list[str], row: Adw.ActionRow, grp: Adw.PreferencesGroup) -> None:
        def _worker() -> None:
            try:
                res = self.window.bridge.merge_contacts(uids)
                removed = len(res.get("removed_uids", []))
                GLib.idle_add(grp.remove, row)
                GLib.idle_add(self.window.show_toast, f"Merged contact ({removed} duplicate removed, backup saved).")
                GLib.idle_add(self.refresh)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Merge failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _confirm_merge_all(self, dups: list[dict[str, Any]], dlg: Adw.Dialog) -> None:
        def _do() -> None:
            dlg.close()

            def _worker() -> None:
                merged_groups = 0
                errors: list[str] = []
                for group in dups:
                    uids = list(dict.fromkeys(str(e["uid"]) for e in group.get("entries", []) if e.get("uid")))
                    if len(uids) < 2:
                        continue
                    try:
                        self.window.bridge.merge_contacts(uids)
                        merged_groups += 1
                    except Exception as exc:
                        errors.append(str(exc))
                msg = f"Merged {merged_groups} duplicate group(s)."
                if errors:
                    msg += f" ({len(errors)} error(s): {errors[0]})"
                GLib.idle_add(self.window.show_toast, msg)
                GLib.idle_add(self.refresh)

            threading.Thread(target=_worker, daemon=True).start()

        show_confirm_dialog(
            self.window,
            heading=f"Merge All {len(dups)} Duplicate Groups?",
            body="Combines all phones, emails, and notes into each group's primary contact and removes duplicate entries. A backup of contacts.db is created first.",
            confirm_label="Merge All",
            destructive=False,
            on_confirm=_do,
        )
