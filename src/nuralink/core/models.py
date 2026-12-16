"""Data models and optional GObject wrappers for NuraLink."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class ConnectionProfile:
    """Saved SSH connection profile for a postmarketOS/Phosh device."""

    id: str
    name: str
    host: str
    user: str = "user"
    port: int = 22
    identity_file: str = ""
    is_default: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConnectionProfile":
        return cls(
            id=str(data.get("id", "usb-nura")),
            name=str(data.get("name", "USB Nura")),
            host=str(data.get("host", "172.16.42.1")),
            user=str(data.get("user", "user")),
            port=int(data.get("port", 22)),
            identity_file=str(data.get("identity_file", "")),
            is_default=bool(data.get("is_default", False)),
        )

    @property
    def target(self) -> str:
        return f"{self.user}@{self.host}"


@dataclass
class SyncRule:
    """Saved rsync synchronization rule."""

    id: str
    name: str
    local_path: str
    remote_path: str
    direction: str = "phone_to_pc"  # phone_to_pc | pc_to_phone | two_way
    excludes: list[str] = field(default_factory=list)
    delete_extraneous: bool = False
    enabled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SyncRule":
        direction = str(data.get("direction", "phone_to_pc"))
        if direction not in ("phone_to_pc", "pc_to_phone", "two_way"):
            direction = "phone_to_pc"
        return cls(
            id=str(data.get("id", "rule")),
            name=str(data.get("name", "Sync Rule")),
            local_path=str(data.get("local_path", "")),
            remote_path=str(data.get("remote_path", "")),
            direction=direction,
            excludes=[str(x) for x in data.get("excludes", []) if str(x).strip()],
            delete_extraneous=bool(data.get("delete_extraneous", False)),
            enabled=bool(data.get("enabled", False)),
        )


@dataclass
class MacroItem:
    """Reusable shell command macro for the Command Console."""

    id: str
    title: str
    command: str
    use_sudo: bool = False
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MacroItem":
        return cls(
            id=str(data.get("id", "macro")),
            title=str(data.get("title", "Macro")),
            command=str(data.get("command", "")),
            use_sudo=bool(data.get("use_sudo", False)),
            description=str(data.get("description", "")),
        )


@dataclass
class ContactPhone:
    number: str
    label: str = "CELL"


@dataclass
class ContactEmail:
    address: str
    label: str = "HOME"


@dataclass
class Contact:
    uid: str
    full_name: str
    phones: list[ContactPhone] = field(default_factory=list)
    emails: list[ContactEmail] = field(default_factory=list)
    note: str = ""
    raw_vcard: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Contact":
        phones = [
            ContactPhone(
                number=str(p.get("number", "")),
                label=str(p.get("label", "CELL")),
            )
            for p in data.get("phones", [])
            if isinstance(p, dict) and p.get("number")
        ]
        emails = [
            ContactEmail(
                address=str(e.get("address", "")),
                label=str(e.get("label", "HOME")),
            )
            for e in data.get("emails", [])
            if isinstance(e, dict) and e.get("address")
        ]
        return cls(
            uid=str(data.get("uid", "")),
            full_name=str(data.get("full_name", "")),
            phones=phones,
            emails=emails,
            note=str(data.get("note", "")),
            raw_vcard=str(data.get("raw_vcard", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "full_name": self.full_name,
            "phones": [{"number": p.number, "label": p.label} for p in self.phones],
            "emails": [{"address": e.address, "label": e.label} for e in self.emails],
            "note": self.note,
        }

    @property
    def primary_phone(self) -> str:
        return self.phones[0].number if self.phones else ""

    @property
    def search_blob(self) -> str:
        parts = [self.full_name.lower()]
        parts.extend(p.number.lower() for p in self.phones)
        parts.extend(normalize_phone(p.number) for p in self.phones)
        parts.extend(e.address.lower() for e in self.emails)
        return " ".join(parts)


@dataclass
class CallRecord:
    id: int
    target: str
    direction: str  # incoming | outgoing | missed
    timestamp: str
    duration: int
    contact_name: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CallRecord":
        return cls(
            id=int(data.get("id", 0)),
            target=str(data.get("target", "")),
            direction=str(data.get("direction", "incoming")),
            timestamp=str(data.get("timestamp", "")),
            duration=int(data.get("duration", 0)),
            contact_name=str(data.get("contact_name", "")),
        )


@dataclass
class SmsThread:
    thread_id: str
    peer: str
    display_name: str
    last_message: str
    last_timestamp: str
    unread_count: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SmsThread":
        return cls(
            thread_id=str(data.get("thread_id", "")),
            peer=str(data.get("peer", "")),
            display_name=str(data.get("display_name", data.get("peer", ""))),
            last_message=str(data.get("last_message", "")),
            last_timestamp=str(data.get("last_timestamp", "")),
            unread_count=int(data.get("unread_count", 0)),
        )


@dataclass
class SmsMessage:
    id: str
    thread_id: str
    sender: str
    body: str
    timestamp: str
    direction: str  # incoming | outgoing

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SmsMessage":
        return cls(
            id=str(data.get("id", "")),
            thread_id=str(data.get("thread_id", "")),
            sender=str(data.get("sender", "")),
            body=str(data.get("body", "")),
            timestamp=str(data.get("timestamp", "")),
            direction=str(data.get("direction", "incoming")),
        )


@dataclass
class ScreenshotFile:
    name: str
    remote_path: str
    size: int
    mtime: float
    local_thumb: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScreenshotFile":
        return cls(
            name=str(data.get("name", "")),
            remote_path=str(data.get("remote_path", "")),
            size=int(data.get("size", 0)),
            mtime=float(data.get("mtime", 0.0)),
        )


@dataclass
class ServiceUnit:
    unit: str
    load: str
    active: str
    sub: str
    description: str
    scope: str = "system"  # system | user

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ServiceUnit":
        return cls(
            unit=str(data.get("unit", "")),
            load=str(data.get("load", "")),
            active=str(data.get("active", "")),
            sub=str(data.get("sub", "")),
            description=str(data.get("description", "")),
            scope=str(data.get("scope", "system")),
        )


def normalize_phone(number: str) -> str:
    """Normalize a phone number for matching (digits only, preserving leading +)."""
    raw = (number or "").strip()
    if not raw:
        return ""
    has_plus = raw.startswith("+")
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return raw.lower()
    return f"+{digits}" if has_plus else digits


def phone_match_keys(number: str) -> list[str]:
    """Return candidate lookup keys for matching national/international variants."""
    norm = normalize_phone(number)
    if not norm:
        return []
    digits = norm.lstrip("+")
    keys = [norm, digits]
    if len(digits) >= 9:
        keys.append(digits[-9:])
    return list(dict.fromkeys(k for k in keys if k))
