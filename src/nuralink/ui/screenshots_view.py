"""View 2: Screenshots Manager with remote grim capture, cached thumbnails, and rsync sync."""

from __future__ import annotations

import datetime
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from nuralink.config import default_cache_dir
from nuralink.core.models import ScreenshotFile
from nuralink.ui.dialogs import show_confirm_dialog


class ScreenshotsView(Gtk.Box):
    """Manage remote screenshots in ~/Pictures/Screenshots with cached local thumbnails."""

    def __init__(self, window: Any) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.window = window
        self.thumb_dir = default_cache_dir() / "thumbs"
        self.thumb_dir.mkdir(parents=True, exist_ok=True)
        self._items: list[ScreenshotFile] = []
        self._selected: set[str] = set()

        # Action Toolbar
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=12, margin_bottom=10, margin_start=16, margin_end=16)

        capture_btn = Gtk.Button(label="Capture Now")
        capture_btn.add_css_class("suggested-action")
        capture_btn.connect("clicked", self._on_capture)

        sync_sel_btn = Gtk.Button(label="Copy Selected")
        sync_sel_btn.connect("clicked", self._on_copy_selected)

        sync_all_btn = Gtk.Button(label="Sync All")
        sync_all_btn.connect("clicked", self._on_sync_all)

        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh List")
        refresh_btn.connect("clicked", lambda *_: self.refresh())

        self.status_lbl = Gtk.Label(label="", xalign=1, hexpand=True)
        self.status_lbl.add_css_class("dim-label")

        for w in (capture_btn, sync_sel_btn, sync_all_btn, refresh_btn, self.status_lbl):
            bar.append(w)
        self.append(bar)

        self.progress = Gtk.ProgressBar(visible=False, margin_start=16, margin_end=16, margin_bottom=6)
        self.append(self.progress)

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.flow = Gtk.FlowBox(
            valign=Gtk.Align.START,
            selection_mode=Gtk.SelectionMode.NONE,
            column_spacing=12,
            row_spacing=12,
            margin_top=8,
            margin_bottom=18,
            margin_start=16,
            margin_end=16,
            min_children_per_line=2,
            max_children_per_line=5,
        )
        scrolled.set_child(self.flow)
        self.append(scrolled)

    def refresh(self) -> None:
        self.status_lbl.set_text("Loading screenshots...")

        def _worker() -> None:
            try:
                items = self.window.bridge.list_screenshots()
                GLib.idle_add(self._populate, items)
            except Exception as exc:
                GLib.idle_add(self._on_error, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_error(self, msg: str) -> None:
        self.status_lbl.set_text("Failed to load")
        self.window.show_toast(f"Screenshots error: {msg}")

    def _populate(self, items: list[ScreenshotFile]) -> None:
        self._items = items
        self._selected.clear()
        while (child := self.flow.get_first_child()) is not None:
            self.flow.remove(child)

        self.status_lbl.set_text(f"{len(items)} screenshot(s)")
        for item in items:
            card = self._build_card(item)
            self.flow.append(card)

    def _build_card(self, item: ScreenshotFile) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("card")
        card.add_css_class("thumb-card")
        card.set_size_request(195, 230)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        chk = Gtk.CheckButton()
        chk.connect("toggled", lambda b, name=item.name: self._toggle_select(name, b.get_active()))
        name_lbl = Gtk.Label(label=item.name, xalign=0, hexpand=True, ellipsize=3)
        top_row.append(chk)
        top_row.append(name_lbl)
        card.append(top_row)

        pic = Gtk.Picture(can_shrink=True)
        pic.set_size_request(180, 140)
        pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        card.append(pic)

        dt = datetime.datetime.fromtimestamp(item.mtime).strftime("%Y-%m-%d %H:%M") if item.mtime else ""
        size_kb = max(1, item.size // 1024)
        meta = Gtk.Label(label=f"{dt} · {size_kb} KB", xalign=0)
        meta.add_css_class("dim-label")
        meta.add_css_class("caption")
        card.append(meta)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4, halign=Gtk.Align.END)
        copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy Image to Desktop Clipboard")
        copy_btn.add_css_class("flat")
        copy_btn.connect("clicked", lambda _b, it=item: self._copy_image_to_clipboard(it))

        open_btn = Gtk.Button(icon_name="document-open-symbolic", tooltip_text="Open Locally")
        open_btn.add_css_class("flat")
        open_btn.connect("clicked", lambda _b, it=item: self._open_locally(it))

        del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete Remote")
        del_btn.add_css_class("flat")
        del_btn.connect("clicked", lambda _b, it=item: self._confirm_delete(it))

        for b in (copy_btn, open_btn, del_btn):
            btns.append(b)
        card.append(btns)

        self._load_thumbnail_async(item, pic)
        return card

    def _toggle_select(self, name: str, active: bool) -> None:
        if active:
            self._selected.add(name)
        else:
            self._selected.discard(name)

    def _local_thumb_path(self, item: ScreenshotFile) -> Path:
        return self.thumb_dir / f"{int(item.mtime)}_{item.name}"

    def _load_thumbnail_async(self, item: ScreenshotFile, pic: Gtk.Picture) -> None:
        thumb = self._local_thumb_path(item)
        if thumb.exists():
            pic.set_filename(str(thumb))
            return

        def _worker() -> None:
            res = self.window.ssh.scp_download(item.remote_path, thumb, timeout=20.0)
            if res.ok and thumb.exists():
                GLib.idle_add(pic.set_filename, str(thumb))

        threading.Thread(target=_worker, daemon=True).start()

    def _ensure_local_file(self, item: ScreenshotFile, on_ready) -> None:
        thumb = self._local_thumb_path(item)
        if thumb.exists():
            on_ready(thumb)
            return

        def _worker() -> None:
            res = self.window.ssh.scp_download(item.remote_path, thumb, timeout=30.0)
            if res.ok and thumb.exists():
                GLib.idle_add(on_ready, thumb)
            else:
                GLib.idle_add(self.window.show_toast, f"Download failed: {res.stderr.strip()}")

        threading.Thread(target=_worker, daemon=True).start()

    def _copy_image_to_clipboard(self, item: ScreenshotFile) -> None:
        def _ready(path: Path) -> None:
            try:
                display = Gdk.Display.get_default()
                if display is None:
                    self.window.show_toast("Clipboard unavailable: no display.")
                    return
                raw = path.read_bytes()
                suffix = path.suffix.lower()
                mime = {
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".webp": "image/webp",
                }.get(suffix, "image/png")
                providers = [Gdk.ContentProvider.new_for_bytes(mime, GLib.Bytes.new(raw))]
                try:
                    tex = Gdk.Texture.new_from_filename(str(path))
                    providers.append(Gdk.ContentProvider.new_for_value(tex))
                except Exception:
                    pass
                provider = (
                    Gdk.ContentProvider.new_union(providers)
                    if len(providers) > 1
                    else providers[0]
                )
                display.get_clipboard().set_content(provider)
                self.window.show_toast(f"Copied {item.name} to desktop clipboard.")
            except Exception as exc:
                self.window.show_toast(f"Clipboard copy failed: {exc}")

        self._ensure_local_file(item, _ready)

    def _open_locally(self, item: ScreenshotFile) -> None:
        def _ready(path: Path) -> None:
            try:
                subprocess.Popen(["xdg-open", str(path)], start_new_session=True)
            except OSError as exc:
                self.window.show_toast(f"Failed to open image: {exc}")

        self._ensure_local_file(item, _ready)

    def _confirm_delete(self, item: ScreenshotFile) -> None:
        show_confirm_dialog(
            self.window,
            heading="Delete Remote Screenshot?",
            body=f"Permanently delete {item.name} from the phone?",
            confirm_label="Delete",
            destructive=True,
            on_confirm=lambda: self._do_delete(item),
        )

    def _do_delete(self, item: ScreenshotFile) -> None:
        def _worker() -> None:
            try:
                self.window.bridge.delete_screenshot(item.remote_path)
                GLib.idle_add(self.window.show_toast, f"Deleted {item.name}")
                GLib.idle_add(self.refresh)
            except Exception as exc:
                GLib.idle_add(self.window.show_toast, f"Delete failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_capture(self, *_args) -> None:
        self.status_lbl.set_text("Capturing screenshot on phone...")

        def _worker() -> None:
            try:
                captured = self.window.bridge.capture_screenshot()
                GLib.idle_add(self._after_capture, captured)
            except Exception as exc:
                GLib.idle_add(self._on_error, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _after_capture(self, item: ScreenshotFile) -> None:
        self.window.show_toast(f"Captured {item.name}")
        if self.window.config_mgr.config.screenshot_auto_copy:
            self._copy_image_to_clipboard(item)
        self.refresh()

    def _run_rsync_transfer(self, selected_names: list[str] | None) -> None:
        local_dir = os.path.expanduser(self.window.config_mgr.config.screenshots_local_dir)
        self.progress.set_visible(True)
        self.progress.set_fraction(0.05)

        def _worker() -> None:
            res = self.window.rsync.sync_screenshots(
                local_dir,
                selected_names=selected_names,
                on_progress=lambda p: GLib.idle_add(self.progress.set_fraction, p),
            )
            GLib.idle_add(self._after_rsync, res.ok, local_dir, res.output)

        threading.Thread(target=_worker, daemon=True).start()

    def _after_rsync(self, ok: bool, local_dir: str, output: str) -> None:
        self.progress.set_visible(False)
        if ok:
            self.window.show_toast(f"Screenshots synced to {local_dir}")
        else:
            self.window.show_toast(f"rsync error: {output[-160:]}")

    def _on_copy_selected(self, *_args) -> None:
        if not self._selected:
            self.window.show_toast("Select at least one screenshot first.")
            return
        self._run_rsync_transfer(sorted(self._selected))

    def _on_sync_all(self, *_args) -> None:
        self._run_rsync_transfer(None)
