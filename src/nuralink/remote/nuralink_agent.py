#!/usr/bin/env python3
"""Self-contained zero-dependency remote JSON agent for Nura (postmarketOS + Phosh).

Executed over SSH on the smartphone. Every subcommand prints a single JSON object:
    {"ok": true, "data": ...}
or
    {"ok": false, "error": "..."}
"""

from __future__ import annotations

import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Environment setup (D-Bus user session & Wayland socket)
# ---------------------------------------------------------------------------

def ensure_user_session_env() -> dict[str, str]:
    """Ensure DBUS_SESSION_BUS_ADDRESS and WAYLAND_DISPLAY are populated."""
    uid = os.getuid()
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    os.environ["XDG_RUNTIME_DIR"] = runtime_dir

    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        bus_path = f"{runtime_dir}/bus"
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_path}"

    if not os.environ.get("WAYLAND_DISPLAY"):
        detected = "wayland-0"
        try:
            sockets = sorted(
                name
                for name in os.listdir(runtime_dir)
                if name.startswith("wayland-") and not name.endswith(".lock")
            )
            if sockets:
                detected = sockets[0]
        except OSError:
            pass
        os.environ["WAYLAND_DISPLAY"] = detected

    return {
        "XDG_RUNTIME_DIR": os.environ["XDG_RUNTIME_DIR"],
        "DBUS_SESSION_BUS_ADDRESS": os.environ["DBUS_SESSION_BUS_ADDRESS"],
        "WAYLAND_DISPLAY": os.environ["WAYLAND_DISPLAY"],
    }


def _run(cmd: list[str], *, input_text: str | None = None, timeout: float = 20.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"Command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out: {' '.join(cmd)}"


# ---------------------------------------------------------------------------
# Safe SQLite snapshot & backup helpers
# ---------------------------------------------------------------------------

def atomic_sqlite_snapshot(src_path: str | Path) -> Path:
    """Create an isolated temporary snapshot of a live SQLite DB without locking it.

    Caller is responsible for deleting the returned temporary Path.
    """
    src = Path(src_path).expanduser()
    if not src.exists():
        raise FileNotFoundError(f"SQLite database not found: {src}")

    fd, tmp_name = tempfile.mkstemp(prefix="nuralink-snap-", suffix=".db", dir="/tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5.0)
        try:
            dst_conn = sqlite3.connect(str(tmp_path))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
        return tmp_path
    except sqlite3.Error:
        # Fallback to plain file copy if URI read-only fails on unusual WAL/shm states.
        shutil.copy2(src, tmp_path)
        return tmp_path


def backup_contacts_db(
    db_path: str | Path | None = None,
    backup_dir: str | Path | None = None,
    keep: int = 10,
) -> str | None:
    """Create a timestamped backup of EDS contacts.db and retain the latest `keep` backups."""
    src = Path(db_path or "~/.local/share/evolution/addressbook/system/contacts.db").expanduser()
    if not src.exists():
        return None

    bdir = Path(backup_dir or "~/.local/share/nuralink/backups").expanduser()
    bdir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = bdir / f"contacts-{stamp}.db"
    snap = atomic_sqlite_snapshot(src)
    try:
        shutil.move(str(snap), str(dest))
    finally:
        if snap.exists():
            try:
                snap.unlink()
            except OSError:
                pass

    existing = sorted(bdir.glob("contacts-*.db"), key=lambda p: p.name, reverse=True)
    for old in existing[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
    return str(dest)


# ---------------------------------------------------------------------------
# vCard 3.0 / 4.0 parsing & serialization
# ---------------------------------------------------------------------------

def _unfold_vcard(raw: str) -> list[str]:
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in text.split("\n"):
        if (line.startswith(" ") or line.startswith("\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _vcard_unescape(val: str) -> str:
    return (
        val.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _vcard_escape(val: str) -> str:
    return (
        (val or "")
        .replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _extract_vcard_type(params_str: str, default: str) -> str:
    types: list[str] = []
    for part in params_str.split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            k, v = part.split("=", 1)
            if k.upper() == "TYPE":
                types.extend(x.strip().upper() for x in v.split(",") if x.strip())
        else:
            up = part.upper()
            if up not in ("VOICE", "INTERNET", "PREF"):
                types.append(up)
    preferred = [t for t in types if t not in ("VOICE", "INTERNET", "PREF")]
    return preferred[0] if preferred else (types[0] if types else default)


def parse_vcard(vcard_text: str, fallback_uid: str = "") -> dict[str, Any]:
    """Parse a single vCard string into a NuraLink contact dictionary."""
    uid = fallback_uid
    full_name = ""
    n_fallback = ""
    phones: list[dict[str, str]] = []
    emails: list[dict[str, str]] = []
    notes: list[str] = []

    for line in _unfold_vcard(vcard_text):
        if ":" not in line:
            continue
        head, value = line.split(":", 1)
        head_parts = head.split(";")
        prop = head_parts[0].strip().upper()
        if "." in prop:
            prop = prop.split(".", 1)[1]
        params = ";".join(head_parts[1:])
        val = _vcard_unescape(value.strip())

        if prop == "UID" and val:
            uid = val
        elif prop == "FN" and val:
            full_name = val
        elif prop == "N" and val and not n_fallback:
            parts = [p.strip() for p in val.split(";") if p.strip()]
            if len(parts) >= 2:
                n_fallback = f"{parts[1]} {parts[0]}".strip()
            elif parts:
                n_fallback = parts[0]
        elif prop == "TEL" and val:
            phones.append({"number": val, "label": _extract_vcard_type(params, "CELL")})
        elif prop == "EMAIL" and val:
            emails.append({"address": val, "label": _extract_vcard_type(params, "HOME")})
        elif prop == "NOTE" and val:
            notes.append(val)

    if not full_name:
        full_name = n_fallback or (phones[0]["number"] if phones else "Unnamed Contact")
    if not uid:
        uid = f"nuralink-{uuid.uuid4().hex[:12]}"

    return {
        "uid": uid,
        "full_name": full_name,
        "phones": phones,
        "emails": emails,
        "note": "\n".join(notes),
        "raw_vcard": vcard_text.strip(),
    }


def split_vcards(vcf_text: str) -> list[str]:
    """Split a multi-contact .vcf file into individual BEGIN:VCARD ... END:VCARD blocks."""
    blocks: list[str] = []
    current: list[str] = []
    inside = False
    for raw_line in (vcf_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        upper = raw_line.strip().upper()
        if upper == "BEGIN:VCARD":
            current = [raw_line]
            inside = True
        elif upper == "END:VCARD" and inside:
            current.append(raw_line)
            blocks.append("\n".join(current))
            current = []
            inside = False
        elif inside:
            current.append(raw_line)
    return blocks


def build_vcard(contact: dict[str, Any]) -> str:
    """Serialize a NuraLink contact dictionary into a vCard 3.0 string."""
    uid = str(contact.get("uid") or f"nuralink-{uuid.uuid4().hex[:12]}")
    fn = str(contact.get("full_name") or "Unnamed Contact").strip()
    parts = fn.split(None, 1)
    given = parts[0] if parts else fn
    family = parts[1] if len(parts) > 1 else ""

    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        f"UID:{_vcard_escape(uid)}",
        f"FN:{_vcard_escape(fn)}",
        f"N:{_vcard_escape(family)};{_vcard_escape(given)};;;",
    ]
    for phone in contact.get("phones", []):
        num = str(phone.get("number", "")).strip()
        if num:
            label = str(phone.get("label", "CELL")).upper() or "CELL"
            lines.append(f"TEL;TYPE={label}:{num}")
    for email in contact.get("emails", []):
        addr = str(email.get("address", "")).strip()
        if addr:
            label = str(email.get("label", "HOME")).upper() or "HOME"
            lines.append(f"EMAIL;TYPE={label}:{addr}")
    note = str(contact.get("note", "")).strip()
    if note:
        lines.append(f"NOTE:{_vcard_escape(note)}")
    lines.append("END:VCARD")
    return "\r\n".join(lines)


# ---------------------------------------------------------------------------
# Contacts: EDS primary + SQLite atomic fallback
# ---------------------------------------------------------------------------

def _get_eds_book_client():
    """Return an open EBook.BookClient if EDS GI bindings are available, else None."""
    ensure_user_session_env()
    try:
        import gi  # type: ignore
        gi.require_version("EDataServer", "1.2")
        gi.require_version("EBook", "1.2")
        gi.require_version("EBookContacts", "1.2")
        from gi.repository import EBook, EBookContacts, EDataServer  # type: ignore

        registry = EDataServer.SourceRegistry.new_sync(None)
        source = registry.ref_default_address_book()
        if source is None:
            return None, None, None
        client = EBook.BookClient.connect_sync(source, 10, None)
        return client, EBook, EBookContacts
    except Exception:
        return None, None, None


def read_contacts_from_sqlite(db_path: str | Path) -> list[dict[str, Any]]:
    """Read vCard contacts safely from an atomic snapshot of EDS contacts.db."""
    snap = atomic_sqlite_snapshot(db_path)
    contacts: list[dict[str, Any]] = []
    try:
        conn = sqlite3.connect(str(snap))
        try:
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [row[0] for row in cur.fetchall()]
            for table in tables:
                cur.execute(f'PRAGMA table_info("{table}")')
                cols = {row[1].lower(): row[1] for row in cur.fetchall()}
                vcard_col = cols.get("vcard") or cols.get("data") or cols.get("ecard")
                if not vcard_col:
                    continue
                uid_col = cols.get("uid") or cols.get("id")
                if uid_col:
                    cur.execute(f'SELECT "{uid_col}", "{vcard_col}" FROM "{table}" WHERE "{vcard_col}" IS NOT NULL')
                    rows = cur.fetchall()
                else:
                    cur.execute(f'SELECT "", "{vcard_col}" FROM "{table}" WHERE "{vcard_col}" IS NOT NULL')
                    rows = cur.fetchall()
                for uid_val, vcard_val in rows:
                    if isinstance(vcard_val, bytes):
                        vcard_str = vcard_val.decode("utf-8", errors="replace")
                    else:
                        vcard_str = str(vcard_val or "")
                    if "BEGIN:VCARD" in vcard_str.upper():
                        contacts.append(parse_vcard(vcard_str, fallback_uid=str(uid_val or "")))
                if contacts:
                    break
        finally:
            conn.close()
    finally:
        if snap.exists():
            try:
                snap.unlink()
            except OSError:
                pass
    contacts.sort(key=lambda c: c["full_name"].lower())
    return contacts


def cmd_contacts_list(db_path: str | None = None) -> dict[str, Any]:
    client, _ebook, ebc = _get_eds_book_client()
    if client is not None and ebc is not None:
        try:
            ok, eds_contacts = client.get_contacts_sync('(contains "x-evolution-any-field" "")', None)
            if ok:
                parsed: list[dict[str, Any]] = []
                for c in eds_contacts:
                    vcard = c.to_string(ebc.VCardFormat.VCARD_30)
                    uid = c.get(ebc.ContactField.UID) or ""
                    parsed.append(parse_vcard(vcard, fallback_uid=str(uid)))
                parsed.sort(key=lambda item: item["full_name"].lower())
                return {
                    "contacts": parsed,
                    "eds_write_available": True,
                    "source": "eds",
                }
        except Exception:
            pass

    target_db = Path(db_path or "~/.local/share/evolution/addressbook/system/contacts.db").expanduser()
    if not target_db.exists():
        return {
            "contacts": [],
            "eds_write_available": client is not None,
            "source": "none",
        }
    return {
        "contacts": read_contacts_from_sqlite(target_db),
        "eds_write_available": client is not None,
        "source": "sqlite",
    }



def _eds_op_flags(ebook: Any, ebc: Any) -> Any:
    for mod in (ebc, ebook):
        enum_cls = getattr(mod, "BookOperationFlags", None)
        if enum_cls is not None and hasattr(enum_cls, "NONE"):
            return enum_cls.NONE
    return 0


def cmd_contacts_save(payload: dict[str, Any]) -> dict[str, Any]:
    backup_path = backup_contacts_db()
    client, ebook, ebc = _get_eds_book_client()
    if client is None or ebook is None or ebc is None:
        raise RuntimeError(
            "EDS Python GI bindings (EBook/EBookContacts) are not installed on the phone. "
            "Install `evolution-data-server` GI typelibs or export/import via .vcf."
        )

    vcard_str = build_vcard(payload)
    contact_obj = ebc.Contact.new_from_vcard(vcard_str)
    uid = str(payload.get("uid") or "").strip()
    if uid and not uid.startswith("new-"):
        try:
            ok_exist, _ = client.get_contact_sync(uid, None)
        except Exception:
            ok_exist = False
        if ok_exist:
            client.modify_contact_sync(contact_obj, _eds_op_flags(ebook, ebc), None)
            return {"uid": uid, "action": "updated", "backup": backup_path}

    ok_add, new_uid = client.add_contact_sync(contact_obj, _eds_op_flags(ebook, ebc), None)
    if not ok_add:
        raise RuntimeError("EDS rejected adding the contact.")
    return {"uid": str(new_uid or uid), "action": "created", "backup": backup_path}


def cmd_contacts_delete(uid: str) -> dict[str, Any]:
    backup_path = backup_contacts_db()
    client, ebook, _ebc = _get_eds_book_client()
    if client is None or ebook is None:
        raise RuntimeError("EDS Python GI bindings are not available on the phone for safe deletion.")
    client.remove_contact_by_uid_sync(uid, _eds_op_flags(ebook, _ebc), None)
    return {"uid": uid, "deleted": True, "backup": backup_path}


def cmd_contacts_export_vcf(db_path: str | None = None) -> dict[str, Any]:
    listing = cmd_contacts_list(db_path=db_path)
    blocks = [c.get("raw_vcard") or build_vcard(c) for c in listing["contacts"]]
    return {"count": len(blocks), "vcf": "\r\n".join(blocks)}


def cmd_contacts_import_vcf(vcf_text: str) -> dict[str, Any]:
    blocks = split_vcards(vcf_text)
    if not blocks:
        raise ValueError("No valid vCard entries found in the provided .vcf file.")
    backup_path = backup_contacts_db()
    client, ebook, ebc = _get_eds_book_client()
    if client is None or ebook is None or ebc is None:
        raise RuntimeError("EDS Python GI bindings are not available on the phone to import .vcf directly.")
    imported = 0
    for block in blocks:
        c = ebc.Contact.new_from_vcard(block)
        client.add_contact_sync(c, _eds_op_flags(ebook, ebc), None)
        imported += 1
    return {"imported": imported, "backup": backup_path}


def find_duplicate_contacts(contacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect contacts sharing normalized phone numbers."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for c in contacts:
        for p in c.get("phones", []):
            digits = "".join(ch for ch in str(p.get("number", "")) if ch.isdigit())
            key = digits[-9:] if len(digits) >= 9 else digits
            if not key:
                continue
            buckets.setdefault(key, []).append(
                {"uid": c["uid"], "full_name": c["full_name"], "number": p.get("number", "")}
            )
    dups: list[dict[str, Any]] = []
    for key, entries in buckets.items():
        unique_uids = {e["uid"] for e in entries}
        if len(unique_uids) > 1:
            dups.append({"key": key, "entries": entries})
    return dups



def merge_contact_dicts(contacts: list[dict[str, Any]], primary_uid: str | None = None) -> dict[str, Any]:
    """Merge multiple contact dicts into one, deduplicating phones, emails, and notes."""
    if not contacts:
        raise ValueError("No contacts provided to merge.")
    primary = None
    if primary_uid:
        for c in contacts:
            if c.get("uid") == primary_uid:
                primary = c
                break
    if primary is None:
        # Prefer contact with the longest non-empty full_name
        primary = max(contacts, key=lambda c: (len(str(c.get("full_name", "")).strip()), len(c.get("phones", []))))

    ordered = [primary] + [c for c in contacts if c is not primary]

    seen_phone_keys: set[str] = set()
    merged_phones: list[dict[str, str]] = []
    seen_emails: set[str] = set()
    merged_emails: list[dict[str, str]] = []
    notes: list[str] = []

    for c in ordered:
        for p in c.get("phones", []):
            num = str(p.get("number", "")).strip()
            if not num:
                continue
            digits = "".join(ch for ch in num if ch.isdigit())
            key = digits[-9:] if len(digits) >= 9 else digits or num.lower()
            if key not in seen_phone_keys:
                seen_phone_keys.add(key)
                merged_phones.append({"number": num, "label": str(p.get("label", "CELL")) or "CELL"})
        for e in c.get("emails", []):
            addr = str(e.get("address", "")).strip()
            if not addr:
                continue
            low = addr.lower()
            if low not in seen_emails:
                seen_emails.add(low)
                merged_emails.append({"address": addr, "label": str(e.get("label", "HOME")) or "HOME"})
        note = str(c.get("note", "")).strip()
        if note and note not in notes:
            notes.append(note)

    return {
        "uid": str(primary.get("uid", "")),
        "full_name": str(primary.get("full_name", "")).strip() or "Unnamed Contact",
        "phones": merged_phones,
        "emails": merged_emails,
        "note": "\n".join(notes),
    }


def cmd_contacts_merge(uids: list[str], primary_uid: str | None = None) -> dict[str, Any]:
    unique_uids = list(dict.fromkeys(str(u).strip() for u in uids if str(u).strip()))
    if len(unique_uids) < 2:
        raise ValueError("Select at least two contacts to merge.")
    backup_path = backup_contacts_db()
    client, ebook, ebc = _get_eds_book_client()
    if client is None or ebook is None or ebc is None:
        raise RuntimeError(
            "EDS Python GI bindings (EBook/EBookContacts) are required on the phone to merge contacts directly."
        )

    listing = cmd_contacts_list()
    by_uid = {c["uid"]: c for c in listing["contacts"]}
    selected = [by_uid[u] for u in unique_uids if u in by_uid]
    if len(selected) < 2:
        raise ValueError("Could not find at least two matching contacts to merge.")

    merged = merge_contact_dicts(selected, primary_uid=primary_uid)
    keep_uid = merged["uid"]
    vcard_str = build_vcard(merged)
    contact_obj = ebc.Contact.new_from_vcard(vcard_str)
    client.modify_contact_sync(contact_obj, _eds_op_flags(ebook, ebc), None)

    removed: list[str] = []
    for c in selected:
        if c["uid"] != keep_uid:
            client.remove_contact_by_uid_sync(c["uid"], _eds_op_flags(ebook, ebc), None)
            removed.append(c["uid"])

    return {"merged_uid": keep_uid, "removed_uids": removed, "backup": backup_path}


# ---------------------------------------------------------------------------
# Call Log: GNOME Calls (~/.local/share/calls/records.db)
# ---------------------------------------------------------------------------

def read_calls_from_sqlite(db_path: str | Path) -> list[dict[str, Any]]:
    """Safely read GNOME Calls history from an atomic SQLite snapshot."""
    snap = atomic_sqlite_snapshot(db_path)
    records: list[dict[str, Any]] = []
    try:
        conn = sqlite3.connect(str(snap))
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            all_tables = [row[0] for row in cur.fetchall()]
            user_tables = [
                t for t in all_tables
                if not t.startswith("sqlite_") and not t.startswith("_gom")
            ]
            lower_map = {t.lower(): t for t in user_tables}
            target_table = (
                lower_map.get("calls")
                or lower_map.get("call")
                or lower_map.get("records")
            )
            if not target_table:
                for cand in user_tables:
                    cur.execute(f'PRAGMA table_info("{cand}")')
                    cnames = {r[1].lower() for r in cur.fetchall()}
                    if cnames & {"target", "number", "phone", "inbound"}:
                        target_table = cand
                        break
            if not target_table:
                target_table = user_tables[0] if user_tables else None
            if not target_table:
                return []
            cur.execute(f'PRAGMA table_info("{target_table}")')
            cols = {row[1].lower() for row in cur.fetchall()}

            order_col = "start" if "start" in cols else ("timestamp" if "timestamp" in cols else "id")
            cur.execute(f'SELECT * FROM "{target_table}" ORDER BY "{order_col}" DESC LIMIT 1000')
            for row in cur.fetchall():
                d = {k.lower(): row[k] for k in row.keys()}
                rec_id = int(d.get("id", 0) or 0)
                target = str(d.get("target") or d.get("number") or d.get("phone") or "").strip()
                inbound = d.get("inbound")
                start_val = d.get("start") or d.get("timestamp") or d.get("stamp") or ""
                answered_val = d.get("answered")
                end_val = d.get("end")
                duration = d.get("duration")

                has_answered_col = "answered" in cols
                was_answered = bool(answered_val) and str(answered_val) not in ("0", "")

                if duration is None:
                    if has_answered_col:
                        duration = _compute_duration_seconds(answered_val, end_val) if was_answered else 0
                    else:
                        duration = _compute_duration_seconds(start_val, end_val)
                else:
                    try:
                        duration = max(0, int(duration))
                    except (TypeError, ValueError):
                        duration = 0

                if inbound is not None:
                    is_in = bool(int(inbound)) if str(inbound).isdigit() else bool(inbound)
                    if is_in:
                        if has_answered_col:
                            direction = "incoming" if was_answered else "missed"
                        else:
                            direction = "incoming" if duration > 0 else "missed"
                    else:
                        direction = "outgoing"
                else:
                    raw_dir = str(d.get("direction", "incoming")).lower()
                    direction = raw_dir if raw_dir in ("incoming", "outgoing", "missed") else "incoming"

                records.append(
                    {
                        "id": rec_id,
                        "target": target,
                        "direction": direction,
                        "timestamp": _format_timestamp(start_val),
                        "duration": int(duration),
                    }
                )
        finally:
            conn.close()
    finally:
        if snap.exists():
            try:
                snap.unlink()
            except OSError:
                pass
    return records


def _parse_ts(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if s.isdigit():
        return float(int(s))
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _compute_duration_seconds(start_val: Any, end_val: Any) -> int:
    t0 = _parse_ts(start_val)
    t1 = _parse_ts(end_val)
    if t0 is not None and t1 is not None and t1 >= t0:
        return int(round(t1 - t0))
    return 0


def _format_timestamp(val: Any) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, (int, float)) or (isinstance(val, str) and val.strip().isdigit()):
        ts = float(val)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, ValueError):
            return str(val)
    s = str(val).strip().replace("T", " ")
    return s[:19]


# ---------------------------------------------------------------------------
# SMS: Chatty (~/.purple/chatty/db/chatty-history.db) + ModemManager
# ---------------------------------------------------------------------------

def read_sms_from_sqlite(
    db_path: str | Path,
    *,
    thread_id: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Defensively read SMS threads or messages from an atomic snapshot of chatty-history.db."""
    snap = atomic_sqlite_snapshot(db_path)
    try:
        conn = sqlite3.connect(str(snap))
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = {row[0].lower(): row[0] for row in cur.fetchall()}

            msg_table = tables.get("messages") or tables.get("message")
            if not msg_table:
                return {"threads": [], "messages": []}

            cur.execute(f'PRAGMA table_info("{msg_table}")')
            mcols = {row[1].lower(): row[1] for row in cur.fetchall()}

            body_col = mcols.get("message") or mcols.get("body") or mcols.get("text") or "message"
            time_col = mcols.get("time") or mcols.get("timestamp") or mcols.get("date") or "time"
            dir_col = mcols.get("direction")
            tid_col = mcols.get("thread_id") or mcols.get("thread")
            who_col = mcols.get("who") or mcols.get("sender") or mcols.get("user_id")
            id_col = mcols.get("id") or "rowid"

            users_map: dict[str, str] = {}
            users_table = tables.get("users")
            if users_table:
                cur.execute(f'PRAGMA table_info("{users_table}")')
                ucols = {row[1].lower(): row[1] for row in cur.fetchall()}
                u_id = ucols.get("id")
                u_name = ucols.get("username") or ucols.get("alias") or ucols.get("phone")
                if u_id and u_name:
                    cur.execute(f'SELECT "{u_id}", "{u_name}" FROM "{users_table}"')
                    for r in cur.fetchall():
                        users_map[str(r[0])] = str(r[1] or "")

            threads_map: dict[str, str] = {}
            threads_table = tables.get("threads")
            if threads_table:
                cur.execute(f'PRAGMA table_info("{threads_table}")')
                tcols = {row[1].lower(): row[1] for row in cur.fetchall()}
                t_id = tcols.get("id")
                t_name = tcols.get("name") or tcols.get("alias") or tcols.get("peer")
                if t_id and t_name:
                    cur.execute(f'SELECT "{t_id}", "{t_name}" FROM "{threads_table}"')
                    for r in cur.fetchall():
                        threads_map[str(r[0])] = str(r[1] or "")

            # Also resolve thread -> peer via thread_members if thread name is blank.
            tm_table = tables.get("thread_members")
            if tm_table and users_map:
                cur.execute(f'PRAGMA table_info("{tm_table}")')
                tmcols = {row[1].lower(): row[1] for row in cur.fetchall()}
                if "thread_id" in tmcols and "user_id" in tmcols:
                    cur.execute(f'SELECT thread_id, user_id FROM "{tm_table}"')
                    for r in cur.fetchall():
                        tid_str = str(r[0])
                        if not threads_map.get(tid_str):
                            uname = users_map.get(str(r[1]), "")
                            if uname:
                                threads_map[tid_str] = uname

            def _norm_direction(val: Any) -> str:
                if isinstance(val, (int, float)):
                    # Chatty: -1 = incoming, 1 = outgoing, 0 = system
                    return "outgoing" if int(val) > 0 else "incoming"
                s = str(val or "").lower()
                if s in ("out", "outgoing", "sent", "1", "true"):
                    return "outgoing"
                return "incoming"

            if thread_id is not None:
                if tid_col:
                    cur.execute(
                        f'SELECT * FROM "{msg_table}" WHERE CAST("{tid_col}" AS TEXT) = ? '
                        f'ORDER BY "{time_col}" ASC LIMIT ?',
                        (str(thread_id), int(limit)),
                    )
                else:
                    cur.execute(
                        f'SELECT * FROM "{msg_table}" ORDER BY "{time_col}" ASC LIMIT ?',
                        (int(limit),),
                    )
                messages: list[dict[str, Any]] = []
                for row in cur.fetchall():
                    d = {k.lower(): row[k] for k in row.keys()}
                    raw_who = str(d.get(who_col.lower(), "") if who_col else "")
                    sender = users_map.get(raw_who, raw_who)
                    messages.append(
                        {
                            "id": str(d.get(id_col.lower(), "")),
                            "thread_id": str(d.get(tid_col.lower(), thread_id) if tid_col else thread_id),
                            "sender": sender,
                            "body": str(d.get(body_col.lower(), "") or ""),
                            "timestamp": _format_timestamp(d.get(time_col.lower())),
                            "direction": _norm_direction(d.get(dir_col.lower()) if dir_col else "incoming"),
                        }
                    )
                return {"messages": messages}

            # Build thread list sorted by latest message.
            cur.execute(f'SELECT * FROM "{msg_table}" ORDER BY "{time_col}" DESC LIMIT 2000')
            seen: dict[str, dict[str, Any]] = {}
            for row in cur.fetchall():
                d = {k.lower(): row[k] for k in row.keys()}
                raw_tid = str(d.get(tid_col.lower(), "") if tid_col else "")
                raw_who = str(d.get(who_col.lower(), "") if who_col else "")
                peer = threads_map.get(raw_tid) or users_map.get(raw_who, raw_who) or raw_tid
                key = raw_tid or peer
                if not key or key in seen:
                    continue
                seen[key] = {
                    "thread_id": key,
                    "peer": peer,
                    "display_name": peer,
                    "last_message": str(d.get(body_col.lower(), "") or "")[:160],
                    "last_timestamp": _format_timestamp(d.get(time_col.lower())),
                    "unread_count": 0,
                }
            return {"threads": list(seen.values())}
        finally:
            conn.close()
    finally:
        if snap.exists():
            try:
                snap.unlink()
            except OSError:
                pass



def _backup_chatty_db(db_path: str | Path, backup_dir: str | Path | None = None, keep: int = 10) -> str | None:
    src = Path(db_path).expanduser()
    if not src.exists():
        return None
    bdir = Path(backup_dir or "~/.local/share/nuralink/backups").expanduser()
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = bdir / f"chatty-{stamp}.db"
    snap = atomic_sqlite_snapshot(src)
    try:
        shutil.move(str(snap), str(dest))
    finally:
        if snap.exists():
            try:
                snap.unlink()
            except OSError:
                pass
    existing = sorted(bdir.glob("chatty-*.db"), key=lambda p: p.name, reverse=True)
    for old in existing[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
    return str(dest)


def delete_sms_message_sqlite(
    db_path: str | Path,
    message_id: str,
    *,
    backup_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Safely back up chatty-history.db and delete a single SMS message by id/rowid."""
    target = Path(db_path).expanduser()
    if not target.exists():
        raise FileNotFoundError(f"Chatty database not found: {target}")
    backup = _backup_chatty_db(target, backup_dir=backup_dir)
    conn = sqlite3.connect(str(target), timeout=10.0)
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0].lower(): row[0] for row in cur.fetchall()}
        msg_table = tables.get("messages") or tables.get("message")
        if not msg_table:
            raise RuntimeError("No messages table found in Chatty database.")
        cur.execute(f'PRAGMA table_info("{msg_table}")')
        mcols = {row[1].lower(): row[1] for row in cur.fetchall()}
        id_col = mcols.get("id") or "rowid"
        cur.execute(f'DELETE FROM "{msg_table}" WHERE CAST("{id_col}" AS TEXT) = ?', (str(message_id),))
        deleted = cur.rowcount
        conn.commit()
        return {"deleted": deleted, "message_id": str(message_id), "backup": backup}
    finally:
        conn.close()


def delete_sms_thread_sqlite(
    db_path: str | Path,
    thread_id: str,
    *,
    backup_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Safely back up chatty-history.db and delete an entire SMS thread and its messages."""
    target = Path(db_path).expanduser()
    if not target.exists():
        raise FileNotFoundError(f"Chatty database not found: {target}")
    backup = _backup_chatty_db(target, backup_dir=backup_dir)
    conn = sqlite3.connect(str(target), timeout=10.0)
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0].lower(): row[0] for row in cur.fetchall()}
        deleted_msgs = 0

        msg_table = tables.get("messages") or tables.get("message")
        if msg_table:
            cur.execute(f'PRAGMA table_info("{msg_table}")')
            mcols = {row[1].lower(): row[1] for row in cur.fetchall()}
            tid_col = mcols.get("thread_id") or mcols.get("thread")
            if tid_col:
                cur.execute(f'DELETE FROM "{msg_table}" WHERE CAST("{tid_col}" AS TEXT) = ?', (str(thread_id),))
                deleted_msgs = cur.rowcount

        tm_table = tables.get("thread_members")
        if tm_table:
            cur.execute(f'DELETE FROM "{tm_table}" WHERE CAST(thread_id AS TEXT) = ?', (str(thread_id),))

        threads_table = tables.get("threads")
        if threads_table:
            cur.execute(f'DELETE FROM "{threads_table}" WHERE CAST(id AS TEXT) = ?', (str(thread_id),))

        conn.commit()
        return {"deleted_messages": deleted_msgs, "thread_id": str(thread_id), "backup": backup}
    finally:
        conn.close()


def escape_mmcli_value(value: str) -> str:
    """Escape a value for mmcli single-quoted key='value' syntax."""
    normalized = (value or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return normalized.replace("\\", "\\\\").replace("'", "\\'")


def cmd_sms_send(number: str, text: str) -> dict[str, Any]:
    cleaned = re.sub(r"[\s\-().]+", "", (number or "").strip())
    if not re.match(r"^\+?[0-9*#]{2,32}$", cleaned):
        raise ValueError(f"Invalid recipient phone number: {number!r}")
    if not (text or "").strip():
        raise ValueError("SMS message text cannot be empty.")

    esc_text = escape_mmcli_value(text)
    esc_num = escape_mmcli_value(cleaned)
    create_cmd = [
        "mmcli",
        "-m",
        "any",
        f"--messaging-create-sms=text='{esc_text}',number='{esc_num}'",
    ]
    rc, out, err = _run(create_cmd, timeout=20.0)
    if rc != 0:
        err_txt = (err or out or "").strip()
        if "not enabled" in err_txt.lower():
            rc_en, out_en, err_en = _run(["mmcli", "-m", "any", "-e"], timeout=15.0)
            if rc_en != 0:
                en_err = (err_en or out_en or "").strip()
                if any(k in en_err.lower() for k in ("not authorized", "permission", "denied", "not permitted")):
                    raise RuntimeError(f"NEEDS_SUDO_MODEM: Modem is not enabled yet ({en_err})")
                raise RuntimeError(f"Modem is not enabled yet and could not be enabled: {en_err or err_txt}")
            time.sleep(1.5)
            rc, out, err = _run(create_cmd, timeout=20.0)
        if rc != 0:
            raise RuntimeError(f"Failed to create SMS: {err.strip() or out.strip()}")

    match = re.search(r"(/org/freedesktop/ModemManager1/SMS/\d+)", out)
    if not match:
        raise RuntimeError(f"Could not parse SMS object path from mmcli output: {out.strip()}")
    sms_path = match.group(1)

    rc2, out2, err2 = _run(["mmcli", "-s", sms_path, "--send"], timeout=30.0)
    if rc2 != 0:
        raise RuntimeError(f"Failed to send SMS ({sms_path}): {err2.strip() or out2.strip()}")
    return {"sent": True, "sms_path": sms_path, "number": cleaned}


def cmd_ussd_run(code: str) -> dict[str, Any]:
    code_clean = (code or "").strip()
    if not re.match(r"^[0-9*#]{1,32}$", code_clean):
        raise ValueError(f"Invalid USSD code: {code!r}")
    rc, out, err = _run(["mmcli", "-m", "any", f"--3gpp-ussd-initiate={code_clean}"], timeout=35.0)
    if rc != 0:
        raise RuntimeError(err.strip() or out.strip() or "USSD request failed.")
    return {"code": code_clean, "response": out.strip()}


def cmd_call_dial(number: str) -> dict[str, Any]:
    ensure_user_session_env()
    cleaned = re.sub(r"[\s\-().]+", "", (number or "").strip())
    if not re.match(r"^\+?[0-9*#]{2,32}$", cleaned):
        raise ValueError(f"Invalid dial number: {number!r}")

    if shutil.which("gnome-calls"):
        subprocess.Popen(
            ["gnome-calls", f"tel:{cleaned}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"dialed": True, "method": "gnome-calls", "number": cleaned}

    rc, out, err = _run(["mmcli", "-m", "any", f"--voice-create-call=number={cleaned}"], timeout=15.0)
    if rc != 0:
        raise RuntimeError(err.strip() or out.strip() or "Unable to initiate voice call.")
    match = re.search(r"(/org/freedesktop/ModemManager1/Call/\d+)", out)
    if match:
        _run(["mmcli", "-o", match.group(1), "--start"], timeout=15.0)
    return {"dialed": True, "method": "mmcli", "number": cleaned}


# ---------------------------------------------------------------------------
# Telemetry (Battery, CPU, Memory/ZRAM, Disk, Deep-Sleep, Modem)
# ---------------------------------------------------------------------------

def _read_text(path: str | Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _read_int(path: str | Path) -> int | None:
    txt = _read_text(path)
    if not txt:
        return None
    try:
        return int(txt)
    except ValueError:
        return None


def _collect_battery() -> dict[str, Any]:
    ps_root = Path("/sys/class/power_supply")
    if not ps_root.exists():
        return {"present": False}
    for entry in sorted(ps_root.iterdir()):
        if _read_text(entry / "type").lower() == "battery":
            cap = _read_int(entry / "capacity")
            status = _read_text(entry / "status") or "Unknown"
            curr_ua = _read_int(entry / "current_now")
            volt_uv = _read_int(entry / "voltage_now")
            temp_tenth = _read_int(entry / "temp")
            health = _read_text(entry / "health") or "Unknown"
            return {
                "present": True,
                "name": entry.name,
                "capacity": cap,
                "status": status,
                "current_ma": round(curr_ua / 1000.0, 1) if curr_ua is not None else None,
                "voltage_v": round(volt_uv / 1_000_000.0, 3) if volt_uv is not None else None,
                "temp_c": round(temp_tenth / 10.0, 1) if temp_tenth is not None else None,
                "health": health,
            }
    return {"present": False}


def _collect_memory_zram() -> dict[str, Any]:
    meminfo: dict[str, int] = {}
    for line in _read_text("/proc/meminfo").splitlines():
        if ":" in line:
            k, rest = line.split(":", 1)
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                meminfo[k.strip()] = int(parts[0])  # KiB
    total_mb = round(meminfo.get("MemTotal", 0) / 1024.0, 1)
    avail_mb = round(meminfo.get("MemAvailable", 0) / 1024.0, 1)
    used_mb = round(max(0.0, total_mb - avail_mb), 1)
    swap_total_mb = round(meminfo.get("SwapTotal", 0) / 1024.0, 1)
    swap_used_mb = round(max(0.0, swap_total_mb - meminfo.get("SwapFree", 0) / 1024.0), 1)

    zram_orig = 0
    zram_compr = 0
    for mm_stat in glob.glob("/sys/block/zram*/mm_stat"):
        parts = _read_text(mm_stat).split()
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            zram_orig += int(parts[0])
            zram_compr += int(parts[1])

    return {
        "total_mb": total_mb,
        "used_mb": used_mb,
        "available_mb": avail_mb,
        "swap_total_mb": swap_total_mb,
        "swap_used_mb": swap_used_mb,
        "zram_orig_mb": round(zram_orig / (1024 * 1024), 1),
        "zram_compr_mb": round(zram_compr / (1024 * 1024), 1),
    }


def _collect_disk(path: str) -> dict[str, Any]:
    try:
        st = os.statvfs(path)
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        used = total - (st.f_bfree * st.f_frsize)
        pct = round((used / total) * 100.0, 1) if total > 0 else 0.0
        return {
            "path": path,
            "total_gb": round(total / (1024**3), 2),
            "used_gb": round(used / (1024**3), 2),
            "free_gb": round(free / (1024**3), 2),
            "percent": pct,
        }
    except OSError:
        return {"path": path, "total_gb": 0.0, "used_gb": 0.0, "free_gb": 0.0, "percent": 0.0}


def _collect_deep_sleep() -> dict[str, Any]:
    stats: dict[str, Any] = {"success": None, "fail": None, "raw": ""}
    stats_dir = Path("/sys/power/suspend_stats")
    if stats_dir.is_dir():
        stats["success"] = _read_int(stats_dir / "success")
        stats["fail"] = _read_int(stats_dir / "fail")
        stats["last_failed_dev"] = _read_text(stats_dir / "last_failed_dev")
    elif stats_dir.is_file():
        raw = _read_text(stats_dir)
        stats["raw"] = raw
        for line in raw.splitlines():
            if ":" in line:
                k, v = [p.strip() for p in line.split(":", 1)]
                if k in ("success", "fail") and v.isdigit():
                    stats[k] = int(v)

    inhibitors: list[str] = []
    rc, out, _ = _run(["systemd-inhibit", "--list", "--no-pager", "--no-legend"], timeout=5.0)
    if rc == 0:
        for line in out.splitlines():
            line = line.strip()
            if line:
                inhibitors.append(line)
    stats["inhibitors"] = inhibitors
    return stats


def _collect_modem() -> dict[str, Any]:
    rc, out, err = _run(["mmcli", "-m", "any", "-J"], timeout=8.0)
    if rc == 0 and out.strip().startswith("{"):
        try:
            doc = json.loads(out)
            modem = doc.get("modem", {})
            generic = modem.get("generic", {})
            g3pp = modem.get("3gpp", {})
            sig = generic.get("signal-quality", {})
            techs = generic.get("access-technologies", [])
            return {
                "available": True,
                "state": generic.get("state", "unknown"),
                "operator": g3pp.get("operator-name") or "—",
                "technology": ", ".join(techs).upper() if isinstance(techs, list) and techs else "—",
                "signal_quality": sig.get("value") if isinstance(sig, dict) else None,
                "sim_status": "Present" if generic.get("sim") and generic.get("sim") != "--" else "Missing",
                "registration": g3pp.get("registration-state", "unknown"),
            }
        except json.JSONDecodeError:
            pass

    rc2, out2, _ = _run(["mmcli", "-m", "any"], timeout=8.0)
    if rc2 != 0:
        return {"available": False, "state": "unavailable", "operator": "—", "technology": "—", "signal_quality": None, "sim_status": "Unknown"}

    def _grab(pattern: str) -> str:
        m = re.search(pattern, out2, re.IGNORECASE)
        return m.group(1).strip() if m else "—"

    sig_str = _grab(r"signal quality:\s*(\d+)%")
    return {
        "available": True,
        "state": _grab(r"state:\s*([^\n]+)"),
        "operator": _grab(r"operator name:\s*([^\n]+)"),
        "technology": _grab(r"access tech:\s*([^\n]+)").upper(),
        "signal_quality": int(sig_str) if sig_str.isdigit() else None,
        "sim_status": "Present" if "sim" in out2.lower() else "Unknown",
        "registration": _grab(r"registration:\s*([^\n]+)"),
    }


def cmd_telemetry() -> dict[str, Any]:
    load_parts = _read_text("/proc/loadavg").split()
    uptime_parts = _read_text("/proc/uptime").split()
    uname = os.uname()
    return {
        "hostname": uname.nodename,
        "kernel": f"{uname.sysname} {uname.release}",
        "arch": uname.machine,
        "uptime_seconds": int(float(uptime_parts[0])) if uptime_parts else 0,
        "cpu_count": os.cpu_count() or 1,
        "loadavg": load_parts[:3] if len(load_parts) >= 3 else ["0.00", "0.00", "0.00"],
        "battery": _collect_battery(),
        "memory": _collect_memory_zram(),
        "disk_root": _collect_disk("/"),
        "disk_home": _collect_disk(str(Path.home())),
        "deep_sleep": _collect_deep_sleep(),
        "modem": _collect_modem(),
    }


# ---------------------------------------------------------------------------
# Clipboard, URLs, Screenshots
# ---------------------------------------------------------------------------

def cmd_clipboard_set(text: str) -> dict[str, Any]:
    ensure_user_session_env()
    # wl-copy forks into background to serve Wayland selection; avoid blocking on stdout.
    proc = subprocess.Popen(
        ["wl-copy"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    assert proc.stdin is not None
    proc.stdin.write((text or "").encode("utf-8"))
    proc.stdin.close()
    time.sleep(0.1)
    return {"copied": True, "length": len(text or "")}


def cmd_clipboard_get() -> dict[str, Any]:
    ensure_user_session_env()
    rc, out, err = _run(["wl-paste", "--no-newline"], timeout=5.0)
    if rc != 0:
        raise RuntimeError(err.strip() or "wl-paste failed (clipboard may be empty).")
    return {"text": out}


def cmd_open_url(url: str) -> dict[str, Any]:
    ensure_user_session_env()
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.IGNORECASE):
        raise ValueError("URL must start with http:// or https://")
    subprocess.Popen(
        ["xdg-open", u],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"opened": True, "url": u}


def cmd_screenshots_list(directory: str = "~/Pictures/Screenshots") -> dict[str, Any]:
    root = Path(directory).expanduser()
    if not root.exists():
        return {"directory": str(root), "files": []}
    items: list[dict[str, Any]] = []
    for p in root.iterdir():
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            st = p.stat()
            items.append(
                {
                    "name": p.name,
                    "remote_path": str(p),
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                }
            )
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"directory": str(root), "files": items}


def cmd_screenshot_capture(directory: str = "~/Pictures/Screenshots") -> dict[str, Any]:
    ensure_user_session_env()
    root = Path(directory).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    fname = f"Screenshot_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    target = root / fname

    errors: list[str] = []
    captured = False

    # 1. Try grim if installed
    if shutil.which("grim"):
        rc, out, err = _run(["grim", str(target)], timeout=15.0)
        if rc == 0 and target.exists():
            captured = True
        else:
            errors.append(f"grim: {(err or out).strip()}")

    # 2. Try Phosh / GNOME Shell built-in D-Bus screenshot service (no extra package needed)
    if not captured and shutil.which("gdbus"):
        rc, out, err = _run(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell.Screenshot",
                "--object-path",
                "/org/gnome/Shell/Screenshot",
                "--method",
                "org.gnome.Shell.Screenshot.Screenshot",
                "false",
                "false",
                str(target),
            ],
            timeout=15.0,
        )
        if rc == 0 and target.exists():
            captured = True
        else:
            errors.append(f"phosh-dbus: {(err or out).strip()}")

    # 3. Fallback to gnome-screenshot if installed
    if not captured and shutil.which("gnome-screenshot"):
        rc, out, err = _run(["gnome-screenshot", "-f", str(target)], timeout=15.0)
        if rc == 0 and target.exists():
            captured = True
        else:
            errors.append(f"gnome-screenshot: {(err or out).strip()}")

    if not captured or not target.exists():
        detail = "; ".join(e for e in errors if e) or "Neither grim, gdbus (Phosh Screenshot), nor gnome-screenshot succeeded."
        raise RuntimeError(f"Screenshot capture failed ({detail})")

    st = target.stat()
    return {
        "name": target.name,
        "remote_path": str(target),
        "size": st.st_size,
        "mtime": st.st_mtime,
    }


def cmd_screenshot_delete(remote_path: str) -> dict[str, Any]:
    target = Path(remote_path).expanduser().resolve()
    allowed_dir = Path("~/Pictures/Screenshots").expanduser().resolve()
    if allowed_dir not in target.parents:
        raise ValueError("Refusing to delete file outside ~/Pictures/Screenshots.")
    if target.exists():
        target.unlink()
    return {"deleted": True, "remote_path": str(target)}


# ---------------------------------------------------------------------------
# System Control Center (Radios, Brightness, Volume, Torch, Services, Logs, APK)
# ---------------------------------------------------------------------------

def _detect_backlight() -> Path | None:
    bl_root = Path("/sys/class/backlight")
    if bl_root.exists():
        entries = sorted(bl_root.iterdir())
        if entries:
            return entries[0]
    return None


def _detect_torch() -> Path | None:
    leds_root = Path("/sys/class/leds")
    if not leds_root.exists():
        return None
    for entry in sorted(leds_root.iterdir()):
        low = entry.name.lower()
        if "flash" in low or "torch" in low:
            return entry
    return None


def _rfkill_state(kind: str) -> bool | None:
    rc, out, _ = _run(["rfkill", "-J"], timeout=5.0)
    if rc == 0 and out.strip().startswith("{"):
        try:
            doc = json.loads(out)
            for entries in doc.values():
                if not isinstance(entries, list):
                    continue
                for item in entries:
                    if str(item.get("type", "")).lower() == kind:
                        return str(item.get("soft", "")).lower() != "blocked"
        except json.JSONDecodeError:
            pass
    rc2, out2, _ = _run(["rfkill", "list", kind], timeout=5.0)
    if rc2 == 0 and out2.strip():
        return "soft blocked: yes" not in out2.lower()
    return None


def cmd_sys_status() -> dict[str, Any]:
    ensure_user_session_env()
    wifi: bool | None = None
    rc_wf, out_wf, _ = _run(["nmcli", "radio", "wifi"], timeout=5.0)
    if rc_wf == 0 and out_wf.strip().lower() in ("enabled", "disabled"):
        wifi = out_wf.strip().lower() == "enabled"
    else:
        wifi = _rfkill_state("wlan")

    bt: bool | None = None
    rc_bt, out_bt, _ = _run(["bluetoothctl", "show"], timeout=5.0)
    if rc_bt == 0 and "Powered:" in out_bt:
        bt = "Powered: yes" in out_bt
    else:
        bt = _rfkill_state("bluetooth")

    nfc = _rfkill_state("nfc")

    mobile_data: bool | None = None
    rc, out, _ = _run(["nmcli", "radio", "wwan"], timeout=5.0)
    if rc == 0:
        mobile_data = out.strip().lower() == "enabled"

    brightness_pct: int | None = None
    rc_b, out_b, _ = _run(["brightnessctl", "-m"], timeout=5.0)
    if rc_b == 0:
        m = re.search(r"(\d+)%", out_b)
        if m:
            brightness_pct = int(m.group(1))
    if brightness_pct is None:
        bl = _detect_backlight()
        if bl is not None:
            cur = _read_int(bl / "brightness")
            mx = _read_int(bl / "max_brightness")
            if cur is not None and mx and mx > 0:
                brightness_pct = round((cur / mx) * 100)

    volume_pct: int | None = None
    muted: bool | None = None
    rc_w, out_w, _ = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=5.0)
    if rc_w == 0 and "Volume:" in out_w:
        m = re.search(r"Volume:\s*([0-9.]+)", out_w)
        if m:
            volume_pct = round(float(m.group(1)) * 100)
        muted = "[MUTED]" in out_w.upper()
    else:
        rc_p, out_p, _ = _run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], timeout=5.0)
        if rc_p == 0:
            m = re.search(r"(\d+)%", out_p)
            if m:
                volume_pct = int(m.group(1))
        rc_m, out_m, _ = _run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"], timeout=5.0)
        if rc_m == 0:
            muted = "yes" in out_m.lower()

    torch_path = _detect_torch()
    torch_on: bool | None = None
    if torch_path is not None:
        val = _read_int(torch_path / "brightness")
        torch_on = bool(val and val > 0)

    return {
        "wifi": wifi,
        "bluetooth": bt,
        "nfc": nfc,
        "mobile_data": mobile_data,
        "brightness": brightness_pct,
        "volume": volume_pct,
        "muted": muted,
        "torch": torch_on,
        "torch_available": torch_path is not None,
    }


def cmd_sys_toggle(control: str, value: Any) -> dict[str, Any]:
    ensure_user_session_env()
    if control == "wifi":
        desired = bool(value)
        state = "on" if desired else "off"
        if desired:
            _run(["rfkill", "unblock", "wlan"], timeout=5.0)
        rc, out, err = _run(["nmcli", "radio", "wifi", state], timeout=10.0)
        if rc != 0:
            msg = (err or out or "nmcli radio wifi failed").strip()
            if any(k in msg.lower() for k in ("not authorized", "permission", "denied", "not permitted")):
                raise RuntimeError(f"NEEDS_SUDO: {msg}")
            raise RuntimeError(msg)
        # Verify state actually changed (rfkill soft-block or polkit can silently block)
        rc_chk, out_chk, _ = _run(["nmcli", "radio", "wifi"], timeout=5.0)
        if rc_chk == 0 and out_chk.strip().lower() in ("enabled", "disabled"):
            actual = out_chk.strip().lower() == "enabled"
            if actual != desired:
                raise RuntimeError("NEEDS_SUDO: Wi-Fi state did not change over unprivileged SSH session.")
        return {"control": control, "value": desired}

    if control == "bluetooth":
        desired = bool(value)
        if desired:
            _run(["rfkill", "unblock", "bluetooth"], timeout=5.0)
        rc, out, err = _run(["bluetoothctl", "power", "on" if desired else "off"], timeout=10.0)
        if rc != 0:
            action = "unblock" if desired else "block"
            rc2, out2, err2 = _run(["rfkill", action, "bluetooth"], timeout=8.0)
            if rc2 != 0:
                msg = (err or err2 or out or "Failed to toggle Bluetooth.").strip()
                if any(k in msg.lower() for k in ("not authorized", "permission", "denied", "not permitted")):
                    raise RuntimeError(f"NEEDS_SUDO: {msg}")
                raise RuntimeError(msg)
        return {"control": control, "value": desired}

    if control == "nfc":
        action = "unblock" if bool(value) else "block"
        rc, out, err = _run(["rfkill", action, "nfc"], timeout=8.0)
        if rc != 0:
            msg = (err or out or f"rfkill {action} nfc failed.").strip()
            if any(k in msg.lower() for k in ("permission", "denied", "not permitted")):
                raise RuntimeError(f"NEEDS_SUDO: {msg}")
            raise RuntimeError(msg)
        return {"control": control, "value": bool(value)}

    if control == "mobile_data":
        state = "on" if bool(value) else "off"
        rc, out, err = _run(["nmcli", "radio", "wwan", state], timeout=8.0)
        if rc != 0:
            msg = (err or out or "nmcli radio wwan failed.").strip()
            if any(k in msg.lower() for k in ("not authorized", "permission", "denied", "not permitted")):
                raise RuntimeError(f"NEEDS_SUDO: {msg}")
            raise RuntimeError(msg)
        return {"control": control, "value": bool(value)}

    if control == "brightness":
        pct = max(1, min(100, int(value)))
        # 1. Phosh / GNOME Settings Daemon over user session D-Bus (no root needed)
        rc_g, _og, _eg = _run(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.SettingsDaemon.Power",
                "--object-path",
                "/org/gnome/SettingsDaemon/Power",
                "--method",
                "org.freedesktop.DBus.Properties.Set",
                "org.gnome.SettingsDaemon.Power.Screen",
                "Brightness",
                f"<int32 {pct}>",
            ],
            timeout=6.0,
        )
        if rc_g == 0:
            return {"control": control, "value": pct, "method": "gsd"}

        # 2. brightnessctl
        rc_b, _ob, err_b = _run(["brightnessctl", "set", f"{pct}%"], timeout=6.0)
        if rc_b == 0:
            return {"control": control, "value": pct, "method": "brightnessctl"}

        bl = _detect_backlight()
        if bl is None:
            raise RuntimeError(err_b.strip() or "No backlight control available.")
        mx = _read_int(bl / "max_brightness") or 255
        raw = max(1, round((pct / 100.0) * mx))

        # 3. systemd-logind SetBrightness
        rc_l, _ol, _el = _run(
            [
                "busctl",
                "call",
                "org.freedesktop.login1",
                "/org/freedesktop/login1/session/auto",
                "org.freedesktop.login1.Session",
                "SetBrightness",
                "ssu",
                "backlight",
                bl.name,
                str(raw),
            ],
            timeout=6.0,
        )
        if rc_l == 0:
            return {"control": control, "value": pct, "method": "logind"}

        # 4. Direct sysfs write
        try:
            (bl / "brightness").write_text(str(raw), encoding="utf-8")
            return {"control": control, "value": pct, "method": "sysfs"}
        except PermissionError as exc:
            raise RuntimeError(f"NEEDS_SUDO: Permission denied writing {bl / 'brightness'}") from exc

    if control == "volume":
        pct = max(0, min(150, int(value)))
        if shutil.which("wpctl"):
            rc, out, err = _run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct}%"], timeout=8.0)
        else:
            rc, out, err = _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"], timeout=8.0)
        if rc != 0:
            raise RuntimeError(err.strip() or out.strip() or "Failed to set volume.")
        return {"control": control, "value": pct}

    if control == "mute":
        if shutil.which("wpctl"):
            arg = "1" if bool(value) else "0"
            rc, out, err = _run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", arg], timeout=8.0)
        else:
            arg = "1" if bool(value) else "0"
            rc, out, err = _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", arg], timeout=8.0)
        if rc != 0:
            raise RuntimeError(err.strip() or out.strip() or "Failed to toggle mute.")
        return {"control": control, "value": bool(value)}

    if control == "torch":
        torch_path = _detect_torch()
        if torch_path is None:
            raise RuntimeError("No flashlight/torch LED detected in /sys/class/leds.")
        mx = _read_int(torch_path / "max_brightness") or 1
        target_val = mx if bool(value) else 0
        try:
            (torch_path / "brightness").write_text(str(target_val), encoding="utf-8")
        except PermissionError as exc:
            raise RuntimeError(f"NEEDS_SUDO: Permission denied writing {torch_path / 'brightness'}") from exc
        return {"control": control, "value": bool(value)}

    raise ValueError(f"Unknown control: {control}")


def cmd_services_list(scope: str = "system") -> dict[str, Any]:
    ensure_user_session_env()
    cmd = ["systemctl"]
    if scope == "user":
        cmd.append("--user")
    cmd.extend(["list-units", "--type=service", "--all", "--no-pager", "--no-legend", "--plain"])
    rc, out, err = _run(cmd, timeout=15.0)
    if rc != 0:
        raise RuntimeError(err.strip() or out.strip() or "systemctl list-units failed.")
    units: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 4:
            units.append(
                {
                    "unit": parts[0],
                    "load": parts[1],
                    "active": parts[2],
                    "sub": parts[3],
                    "description": parts[4] if len(parts) > 4 else "",
                    "scope": scope,
                }
            )
    return {"scope": scope, "units": units}


def cmd_service_action(unit: str, action: str, scope: str = "system") -> dict[str, Any]:
    ensure_user_session_env()
    if action not in ("start", "stop", "restart", "status"):
        raise ValueError(f"Invalid service action: {action}")
    if not re.match(r"^[A-Za-z0-9@._:-]+$", unit):
        raise ValueError(f"Invalid unit name: {unit}")
    cmd = ["systemctl"]
    if scope == "user":
        cmd.append("--user")
    cmd.extend([action, unit, "--no-pager"])
    rc, out, err = _run(cmd, timeout=20.0)
    if action != "status" and rc != 0:
        raise RuntimeError(err.strip() or out.strip() or f"systemctl {action} {unit} failed.")
    return {"unit": unit, "action": action, "returncode": rc, "output": (out + err).strip()}


def cmd_logs_journal(unit: str = "", priority: str = "", lines: int = 200) -> dict[str, Any]:
    cmd = ["journalctl", "--no-pager", "-n", str(max(10, min(5000, int(lines))))]
    if unit:
        cmd.extend(["-u", unit])
    if priority:
        cmd.extend(["-p", priority])
    rc, out, err = _run(cmd, timeout=20.0)
    if rc != 0 and not out:
        raise RuntimeError(err.strip() or "journalctl failed.")
    return {"text": out}


def cmd_logs_dmesg(lines: int = 200, priority: str = "") -> dict[str, Any]:
    limit = max(10, min(5000, int(lines)))
    level_map = {
        "err": "err,crit,alert,emerg",
        "warning": "warn,err,crit,alert,emerg",
        "info": "info,notice,warn,err,crit,alert,emerg",
        "debug": "debug,info,notice,warn,err,crit,alert,emerg",
    }
    dmesg_cmd = ["dmesg", "-T"]
    if priority in level_map:
        dmesg_cmd.extend(["-l", level_map[priority]])

    rc, out, err = _run(dmesg_cmd, timeout=15.0)
    if rc != 0 and "-T" in dmesg_cmd:
        fallback_cmd = [a for a in dmesg_cmd if a != "-T"]
        rc, out, err = _run(fallback_cmd, timeout=15.0)

    if rc == 0 and out is not None:
        tail = "\n".join(out.splitlines()[-limit:])
        return {"text": tail, "source": "dmesg"}

    # Fallback: try kernel journal (`journalctl -k`) which often works without sudo
    jcmd = ["journalctl", "-k", "--no-pager", "-n", str(limit)]
    if priority:
        jcmd.extend(["-p", priority])
    rc_j, out_j, err_j = _run(jcmd, timeout=15.0)
    if rc_j == 0 and out_j.strip():
        return {"text": out_j, "source": "journalctl -k"}

    err_msg = (err or err_j or "dmesg read kernel buffer failed").strip()
    if "not permitted" in err_msg.lower() or "permission denied" in err_msg.lower():
        raise RuntimeError(f"DMESG_NEEDS_SUDO: {err_msg}")
    raise RuntimeError(err_msg)


def parse_apk_upgrade_line(line: str) -> dict[str, str] | None:
    """Parse a line from `apk version -l '<'` such as `wireplumber-0.5.20-r0  < 0.5.21-r1`."""
    s = (line or "").strip()
    if not s or s.startswith("Installed:") or "<" not in s:
        return None
    left, right = s.split("<", 1)
    left = left.strip()
    available = right.strip()
    m = re.match(r"^(.+?)-([0-9][0-9A-Za-z._~+-]*-r\d+)$", left)
    if m:
        pkg_name, installed = m.group(1), m.group(2)
    else:
        parts = left.rsplit("-", 1)
        pkg_name = parts[0]
        installed = parts[1] if len(parts) > 1 else ""
    return {
        "name": pkg_name,
        "installed": installed,
        "available": available,
        "raw": s,
    }


def cmd_apk_upgrades() -> dict[str, Any]:
    rc, out, err = _run(["apk", "version", "-l", "<"], timeout=25.0)
    if rc != 0 and not out:
        raise RuntimeError(err.strip() or "apk version failed.")
    upgrades = [ln.strip() for ln in out.splitlines() if ln.strip() and not ln.startswith("Installed:")]
    items = [p for p in (parse_apk_upgrade_line(ln) for ln in upgrades) if p is not None]
    return {"upgrades": upgrades, "items": items, "count": len(items)}


def cmd_apk_installed(query: str = "") -> dict[str, Any]:
    rc, out, err = _run(["apk", "info", "-v"], timeout=20.0)
    if rc != 0:
        raise RuntimeError(err.strip() or "apk info failed.")
    pkgs = sorted(ln.strip() for ln in out.splitlines() if ln.strip())
    q = (query or "").strip().lower()
    if q:
        pkgs = [p for p in pkgs if q in p.lower()]
    return {"packages": pkgs[:1500], "total": len(pkgs)}


def cmd_power_action(action: str) -> dict[str, Any]:
    ensure_user_session_env()
    if action == "lock":
        rc, out, err = _run(["loginctl", "lock-session"], timeout=10.0)
        if rc != 0:
            raise RuntimeError(err.strip() or out.strip() or "Failed to lock session.")
        return {"action": "lock", "done": True}
    if action == "suspend":
        rc, out, err = _run(["systemctl", "suspend"], timeout=10.0)
        if rc != 0:
            raise RuntimeError(err.strip() or out.strip() or "systemctl suspend failed.")
        return {"action": "suspend", "done": True}
    if action == "reboot":
        rc, out, err = _run(["systemctl", "reboot"], timeout=10.0)
        if rc != 0:
            raise RuntimeError(err.strip() or out.strip() or "systemctl reboot failed.")
        return {"action": "reboot", "done": True}
    if action == "bootloader":
        rc, out, err = _run(["systemctl", "reboot", "--firmware-setup"], timeout=10.0)
        if rc != 0:
            rc2, out2, err2 = _run(["reboot", "bootloader"], timeout=10.0)
            if rc2 != 0:
                raise RuntimeError(err2.strip() or out2.strip() or err.strip() or "Reboot to bootloader failed.")
        return {"action": "bootloader", "done": True}
    if action == "poweroff":
        rc, out, err = _run(["systemctl", "poweroff"], timeout=10.0)
        if rc != 0:
            raise RuntimeError(err.strip() or out.strip() or "systemctl poweroff failed.")
        return {"action": "poweroff", "done": True}
    raise ValueError(f"Unknown power action: {action}")


# ---------------------------------------------------------------------------
# CLI Dispatcher
# ---------------------------------------------------------------------------

def dispatch(argv: list[str], stdin_text: str = "") -> dict[str, Any]:
    ensure_user_session_env()
    if not argv:
        return {"ok": False, "error": "Missing subcommand."}
    cmd = argv[0]
    args = argv[1:]
    payload: dict[str, Any] = {}
    if stdin_text.strip():
        try:
            parsed = json.loads(stdin_text)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            pass

    try:
        if cmd == "ping":
            data: Any = {"pong": True, "env": ensure_user_session_env()}
        elif cmd == "telemetry":
            data = cmd_telemetry()
        elif cmd == "clipboard_set":
            data = cmd_clipboard_set(str(payload.get("text", "")))
        elif cmd == "clipboard_get":
            data = cmd_clipboard_get()
        elif cmd == "open_url":
            data = cmd_open_url(str(payload.get("url") or (args[0] if args else "")))
        elif cmd == "screenshots_list":
            data = cmd_screenshots_list(str(payload.get("directory", "~/Pictures/Screenshots")))
        elif cmd == "screenshot_capture":
            data = cmd_screenshot_capture(str(payload.get("directory", "~/Pictures/Screenshots")))
        elif cmd == "screenshot_delete":
            data = cmd_screenshot_delete(str(payload.get("remote_path") or (args[0] if args else "")))
        elif cmd == "contacts_list":
            data = cmd_contacts_list(payload.get("db_path"))
        elif cmd == "contacts_save":
            data = cmd_contacts_save(payload)
        elif cmd == "contacts_delete":
            data = cmd_contacts_delete(str(payload.get("uid") or (args[0] if args else "")))
        elif cmd == "contacts_export_vcf":
            data = cmd_contacts_export_vcf(payload.get("db_path"))
        elif cmd == "contacts_import_vcf":
            data = cmd_contacts_import_vcf(str(payload.get("vcf", "")))
        elif cmd == "contacts_duplicates":
            listing = cmd_contacts_list(payload.get("db_path"))
            data = {"duplicates": find_duplicate_contacts(listing["contacts"])}
        elif cmd == "contacts_merge":
            data = cmd_contacts_merge(
                list(payload.get("uids", [])),
                primary_uid=payload.get("primary_uid"),
            )
        elif cmd == "calls_list":
            db = payload.get("db_path") or "~/.local/share/calls/records.db"
            data = {"calls": read_calls_from_sqlite(db) if Path(db).expanduser().exists() else []}
        elif cmd == "call_dial":
            data = cmd_call_dial(str(payload.get("number") or (args[0] if args else "")))
        elif cmd == "sms_threads":
            db = payload.get("db_path") or "~/.purple/chatty/db/chatty-history.db"
            data = read_sms_from_sqlite(db) if Path(db).expanduser().exists() else {"threads": []}
        elif cmd == "sms_messages":
            db = payload.get("db_path") or "~/.purple/chatty/db/chatty-history.db"
            tid = str(payload.get("thread_id") or (args[0] if args else ""))
            data = read_sms_from_sqlite(db, thread_id=tid) if Path(db).expanduser().exists() else {"messages": []}
        elif cmd == "sms_send":
            data = cmd_sms_send(str(payload.get("number", "")), str(payload.get("text", "")))
        elif cmd == "sms_delete_message":
            db = payload.get("db_path") or "~/.purple/chatty/db/chatty-history.db"
            data = delete_sms_message_sqlite(db, str(payload.get("message_id", "")))
        elif cmd == "sms_delete_thread":
            db = payload.get("db_path") or "~/.purple/chatty/db/chatty-history.db"
            data = delete_sms_thread_sqlite(db, str(payload.get("thread_id", "")))
        elif cmd == "ussd_run":
            data = cmd_ussd_run(str(payload.get("code") or (args[0] if args else "")))
        elif cmd == "sys_status":
            data = cmd_sys_status()
        elif cmd == "sys_toggle":
            data = cmd_sys_toggle(str(payload.get("control", "")), payload.get("value"))
        elif cmd == "services_list":
            data = cmd_services_list(str(payload.get("scope", "system")))
        elif cmd == "service_action":
            data = cmd_service_action(
                str(payload.get("unit", "")),
                str(payload.get("action", "status")),
                str(payload.get("scope", "system")),
            )
        elif cmd == "logs_journal":
            data = cmd_logs_journal(
                str(payload.get("unit", "")),
                str(payload.get("priority", "")),
                int(payload.get("lines", 200)),
            )
        elif cmd == "logs_dmesg":
            data = cmd_logs_dmesg(int(payload.get("lines", 200)), str(payload.get("priority", "")))
        elif cmd == "apk_upgrades":
            data = cmd_apk_upgrades()
        elif cmd == "apk_installed":
            data = cmd_apk_installed(str(payload.get("query", "")))
        elif cmd == "power_action":
            data = cmd_power_action(str(payload.get("action", "")))
        else:
            return {"ok": False, "error": f"Unknown subcommand: {cmd}"}
        return {"ok": True, "data": data}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def main() -> int:
    stdin_text = ""
    if not sys.stdin.isatty():
        try:
            stdin_text = sys.stdin.read()
        except OSError:
            stdin_text = ""
    result = dispatch(sys.argv[1:], stdin_text=stdin_text)
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
