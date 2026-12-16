# NuraLink

[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![GTK 4 + Libadwaita](https://img.shields.io/badge/GTK-4%20%2B%20Libadwaita-purple.svg)](https://gitlab.gnome.org/GNOME/libadwaita)

A native **GTK 4 + Libadwaita** desktop companion for controlling and managing a
**Nura (postmarketOS + Phosh)** smartphone over SSH from **Void Linux (`x86_64-musl`) + GNOME (Wayland)**.

Zero `pip` or C-extension dependencies — built strictly with the Python 3.11+ standard library,
system GTK4/Libadwaita GI bindings, and native CLI tools (`ssh`, `scp`, `rsync`, `gio`).

---

## Features

NuraLink is organized as eight sidebar views plus a persistent connection card.

### Dashboard & live telemetry
- Battery capacity, charging status, current (mA), voltage and temperature.
- CPU load averages, core count, RAM/Swap/ZRAM usage (compressed vs. original).
- Root and `/home` disk usage.
- Cellular modem operator, technology (LTE/5G/…), signal quality, SIM status and state via ModemManager.
- Kernel version, architecture and uptime.
- **Deep-sleep diagnostics**: kernel suspend counters (`/sys/power/suspend_stats`) and active `systemd-inhibit` locks.
- Configurable auto-refresh (3–60 s, default 8 s), with silent background polling.
- **Quick Actions**: push/pull the desktop clipboard to/from the phone, open a URL in the phone's browser,
  open the phone over SFTP in GNOME Files (`gio mount`), or open a full interactive SSH terminal.

### Screenshots
- Capture a screenshot on the phone with `grim` directly from the desktop.
- Gallery of `~/Pictures/Screenshots` with locally cached thumbnails (downloaded over `scp`).
- Copy an image straight to the desktop clipboard, open it locally, or delete it remotely.
- **Sync All** or **Copy Selected** to the desktop over `rsync` with a progress bar.
- Optional automatic clipboard copy after each capture.

### Folder sync
- Saved, editable `rsync` rules with three directions: **Phone → PC**, **PC → Phone**, and
  **Two-Way (newest wins)** — the two-way mode uses `rsync -u` in both directions and never `--delete`.
- Per-rule enable switches, exclude patterns, and optional `--delete` (always confirmed first).
- **Dry-run preview** before touching files.
- Run a single rule or all enabled rules sequentially, with cancel support, progress reporting
  and an expandable live `rsync` output log.
- Five ready-made presets (Screenshots, Camera & Pictures, Documents, Downloads, Voice Memos),
  disabled by default until you review their paths.

### Contacts
- Virtualized `Gtk.ListView` that stays smooth with 2,000+ contacts.
- Instant search across names, phone numbers and emails.
- Create, edit and delete contacts with a native editor.
- Primary write path through **Evolution Data Server (EDS)** GI bindings; automatic fallback to
  safe read-only atomic SQLite snapshots with a visible banner when EDS typelibs are missing.
- `.vcf` import and export.
- **Duplicate phone-number detection** with one-click merge (individual groups or all at once).
- Call or start an SMS thread directly from a contact's phone number.

### Call log
- Reads GNOME Calls history (`records.db`) through atomic SQLite snapshots — the live database is never locked.
- Virtualized list with contact-name resolution.
- Filters for **All / Incoming / Outgoing / Missed** and free-text search.
- Per-row actions: dial on the phone, jump to the SMS thread, copy the number, or add it as a new contact.
- One-click **CSV export** of the full call history.

### SMS messages
- Chatty conversation threads with a split-pane chat timeline and native message bubbles.
- Send SMS through **ModemManager** (`mmcli`), with an automatic sudo prompt to enable the modem when needed.
- **USSD runner** for codes such as `*100#` or `*222#`.
- Delete a single message or an entire thread, with an automatic timestamped database backup first.
- Export a conversation as `.txt` or `.csv`.
- Search conversations by contact, number or message text.

### System control
A tabbed control center for the phone:

- **Hardware** — Wi-Fi, Bluetooth, NFC, mobile data and flashlight/torch switches;
  screen brightness and audio volume sliders (debounced), and a mute toggle.
  Controls that require privileges trigger an inline sudo password prompt instead of failing silently.
- **Services** — browse and filter systemd units in **system** or **user (`--user`)** scope,
  with pinned units listed first; start, stop, restart or inspect the status of any unit.
- **Logs** — fetch `journalctl` or `dmesg` output with optional unit filter, priority and line count,
  filter the fetched lines locally, and save them to a file.
- **Packages & Power** — `apk` upgrade checks with a per-package selection list, streaming
  `apk update` / `apk upgrade` output with a **Stop** button, installation of a local `.apk`
  (uploaded and installed with `apk add --allow-untrusted`), and inspection of installed packages.
  - **Use Laptop Internet**: an ephemeral localhost HTTP/HTTPS proxy shared over SSH reverse forwarding,
    so `apk` works even when the phone has no network of its own.
  - Power actions: lock, suspend, reboot, reboot to bootloader/fastboot, and power off —
    destructive actions always require confirmation.

### Console & macros
- Run arbitrary shell commands on the phone with live streaming stdout/stderr.
- Optional `sudo` execution with a password prompt, plus a **Stop** button.
- Save reusable one-click **macros** (title, command, description, sudo flag), pre-seeded with
  Phosh restart, suspend diagnostics, kernel error and modem summary macros.
- Open a full interactive SSH terminal in your preferred terminal emulator.

### App-wide
- Multiple SSH connection profiles (USB and Wi-Fi presets included) with a sidebar profile switcher.
- Connection card with live status dot, latency in milliseconds, and automatic re-checks every 15 seconds.
- Detects authentication failures and surfaces a prominent **Setup SSH Key (`ssh-copy-id`)** button.
- Native Preferences dialog: manage profiles, set the screenshots folder, toggle auto-copy and
  dashboard auto-refresh, adjust the refresh interval, choose a preferred terminal and scale the UI font.
- App font scaling from 80 % to 160 %, also available from the sidebar and with keyboard shortcuts.
- Non-blocking UI: every SSH, `rsync` and telemetry call runs on a background thread and returns via `GLib.idle_add`.

### Keyboard shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+Q` | Quit |
| `Ctrl+,` | Preferences |
| `Ctrl++` / `Ctrl+=` | Increase font size |
| `Ctrl+-` | Decrease font size |
| `Ctrl+0` | Reset font size to 100 % |

---

## 1. Dependencies (Void Linux `x86_64-musl`)

Install the required system packages on your Void Linux desktop:

```sh
sudo xbps-install -S python3 python3-gobject gtk4 libadwaita openssh rsync
```

Optional desktop packages used by Quick Actions (already present on a standard GNOME install):
- `nautilus` + `gvfs` (for *Open Phone in GNOME Files* via `gio mount sftp://...`)
- `gnome-console` (`kgx`) or `gnome-terminal` or `xterm` (for *Open External SSH Terminal* and `ssh-copy-id`)

### Recommended phone-side tools (postmarketOS / Alpine)
Most are pre-installed on Phosh images:
- `python3`, `wl-clipboard` (`wl-copy` / `wl-paste`), `grim`, `modemmanager` (`mmcli`), `networkmanager` (`nmcli`), `brightnessctl`, `wireplumber` (`wpctl`) or `pulseaudio-utils` (`pactl`), `gnome-calls`, `chatty`.
- For direct Evolution Data Server (EDS) contact writes, ensure `evolution-data-server` GI typelibs and `py3-gobject3` are installed on the phone. Without them, NuraLink automatically falls back to safe read-only atomic SQLite snapshots plus `.vcf` export.

---

## 2. SSH key setup (`ssh-copy-id`)

NuraLink uses multiplexed OpenSSH in `BatchMode=yes` so background polling and UI actions never hang waiting for a password prompt.

1. Connect your Nura smartphone via USB (default USB networking IP is `172.16.42.1`, username `user`).
2. Generate an SSH key on Void Linux if you don't already have one:
   ```sh
   ssh-keygen -t ed25519 -C "void-desktop"
   ```
3. Copy your public key to the phone:
   ```sh
   ssh-copy-id user@172.16.42.1
   ```
4. Verify passwordless login:
   ```sh
   ssh -o BatchMode=yes user@172.16.42.1 echo ok
   ```

You can also click **Setup SSH Key (ssh-copy-id)** directly in NuraLink's sidebar (when authentication is needed) or in **Preferences → Connection**.

---

## 3. Installation

```sh
./install.sh
```

This installs:
- Application source to `~/.local/share/nuralink/`
- Launcher executable to `~/.local/bin/nuralink`
- Desktop entry to `~/.local/share/applications/io.github.nuralink.App.desktop`
- SVG icon to `~/.local/share/icons/hicolor/scalable/apps/io.github.nuralink.App.svg`

To uninstall:

```sh
./uninstall.sh
```

To run directly from the source tree without installing:

```sh
PYTHONPATH=src python3 -m nuralink.main
```

### Configuration and cache
- Settings: `~/.config/nuralink/config.json` (profiles, sync rules, macros, UI preferences)
- Cache and screenshot thumbnails: `~/.cache/nuralink/`
- Remote contact backups: `~/.local/share/nuralink/backups/` on the phone (last 10 retained)

---

## 4. Architecture

- **Multiplexed SSH transport (`src/nuralink/core/ssh_client.py`):**
  Uses native `ssh` with `ControlMaster=auto`, `ControlPersist=10m`, `ControlPath=$XDG_RUNTIME_DIR/nuralink-%r@%h:%p`, `ConnectTimeout=5`, `ServerAliveInterval=15`, and `BatchMode=yes`. Cleanly closes sockets opened by NuraLink via `ssh -O exit` on quit.
- **Self-contained remote JSON agent (`src/nuralink/remote/nuralink_agent.py`):**
  Automatically synced to `~/.local/share/nuralink/agent.py` on the phone and verified by SHA-256 hash on connect. Exports `DBUS_SESSION_BUS_ADDRESS` and `WAYLAND_DISPLAY` for user-session tools and returns structured JSON (`{"ok": true, "data": ...}`).
- **Safe database access:**
  - `contacts.db`: Timestamped backup in `~/.local/share/nuralink/backups/` (retaining the last 10) before any mutation; EDS GI primary path with atomic SQLite snapshot fallback.
  - `records.db` (GNOME Calls) & `chatty-history.db` (Chatty SMS): Read exclusively via atomic SQLite `.backup()` snapshots in `/tmp` so live databases are never locked or modified. Deletions always create a backup first.
- **Offline package proxy (`src/nuralink/core/local_proxy.py`):**
  An ephemeral localhost-only HTTP/HTTPS forward proxy combined with SSH reverse forwarding, letting an offline phone reach the desktop's internet connection for `apk` without root or NAT configuration.
- **Non-blocking virtualized UI:**
  All SSH, `rsync`, and telemetry calls execute on background threads with `GLib.idle_add` callbacks. Contacts, Call Log, and SMS Threads use `Gtk.ListView` + `Gio.ListStore` + `Gtk.SignalListItemFactory` + `Gtk.FilterListModel` for instantaneous scrolling and filtering with 2,000+ entries.

---

## 5. Testing

Run syntax verification and the automated unit test suite (including mock SSH transport and synthetic SQLite fixtures):

```sh
python3 -m compileall src tests
python3 -m unittest discover -s tests -v
```

---

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
