"""Live chat — real-time customer support chat.

A visitor (or a signed-in user) opens the chat widget and writes;
staff with the chat.reply permission (and the admin) answer from
the support-chat inbox. Messages appear on both sides WITHOUT a
page reload: the widget and the inbox both read a server-sent
events (SSE) stream, with a plain ``?since=`` poll as the fallback.

- The chat is OFF by default. The admin turns it on from the admin
  panel; when it is off, no chat icon shows anywhere and the public
  endpoints answer 503.
- Conversations keep their full history. A conversation is open
  until staff close it; a closed conversation takes no new
  messages.
- Agent online/offline: staff presence comes from staff.py
  (last_seen_at) — the public status endpoint reports how many
  support agents are online right now.
- Chat is separate from the ticket system (support_tickets): a chat
  is a live conversation, a ticket is a tracked case.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_STAFF_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "live_chat.json"

_LOCK = threading.RLock()
MAX_MESSAGE_LEN = 2000


class ChatError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_store() -> dict:
    return {"settings": {"enabled": False}, "conversations": []}


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                base = _default_store()
                for key, value in base.items():
                    data.setdefault(key, value)
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return _default_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


def is_enabled() -> bool:
    with _LOCK:
        return bool(_load().get("settings", {}).get("enabled"))


def set_enabled(enabled: bool) -> dict:
    with _LOCK:
        store = _load()
        store["settings"]["enabled"] = bool(enabled)
        _save(store)
        return dict(store["settings"])


def require_enabled() -> None:
    if not is_enabled():
        raise ChatError(503, "Live chat is turned off.")


def create_conversation(visitor_key: str | None, user_email: str | None,
                        name: str | None = None) -> dict:
    require_enabled()
    visitor_key = (visitor_key or "").strip()
    user_email = (user_email or "").strip().lower() or None
    if not visitor_key and not user_email:
        raise ChatError(422, "Start the chat first.")
    with _LOCK:
        store = _load()
        # Reuse the visitor's open conversation instead of opening
        # a new one on every page load.
        for conv in store.get("conversations", []):
            if conv.get("status") == "open":
                if user_email and conv.get("user_email") == user_email:
                    return dict(conv)
                if (not user_email and visitor_key
                        and conv.get("visitor_key") == visitor_key):
                    return dict(conv)
        conv = {
            "id": f"chat_{uuid.uuid4().hex[:10]}",
            "visitor_key": visitor_key or None,
            "user_email": user_email,
            "name": (name or "").strip() or None,
            "status": "open",
            "assigned_to": None,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "messages": [],
        }
        store["conversations"].append(conv)
        _save(store)
        return dict(conv)


def get_conversation(conv_id: str) -> dict | None:
    with _LOCK:
        for conv in _load().get("conversations", []):
            if conv.get("id") == conv_id:
                return dict(conv)
    return None


def _visible(conv: dict, email: str | None, visitor_key: str | None) -> bool:
    """A visitor sees only their own conversation (their key or
    their account email). Staff/admin see every conversation —
    the route enforces that, not this helper."""
    if email and conv.get("user_email") == email:
        return True
    if visitor_key and conv.get("visitor_key") == visitor_key:
        return True
    return False


def list_conversations() -> list[dict]:
    with _LOCK:
        rows = [dict(c) for c in _load().get("conversations", [])]
    rows.sort(key=lambda c: c.get("updated_at") or "", reverse=True)
    return rows


def _check_text(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise ChatError(422, "Write a message first.")
    if len(text) > MAX_MESSAGE_LEN:
        raise ChatError(422, "The message is too long (2000 characters maximum).")
    return text


def post_message(conv_id: str, sender: str, text: str,
                 sender_email: str | None = None,
                 sender_name: str | None = None) -> dict:
    """Add one message. sender is 'visitor' or 'staff'."""
    require_enabled()
    text = _check_text(text)
    with _LOCK:
        store = _load()
        for conv in store.get("conversations", []):
            if conv.get("id") == conv_id:
                if conv.get("status") != "open":
                    raise ChatError(409, "This chat is closed. Start a new chat.")
                message = {
                    "id": f"msg_{uuid.uuid4().hex[:10]}",
                    "sender": sender,
                    "sender_email": (sender_email or "").strip().lower() or None,
                    "sender_name": (sender_name or "").strip() or None,
                    "text": text,
                    "created_at": _now_iso(),
                }
                conv.setdefault("messages", []).append(message)
                conv["updated_at"] = _now_iso()
                _save(store)
                return dict(message)
    raise ChatError(404, "Chat not found.")


def messages_since(conv_id: str, since: str | None = None) -> list[dict]:
    """Messages after ``since`` (an ISO timestamp, or a message id).
    The polling fallback for clients without SSE."""
    conv = get_conversation(conv_id)
    if conv is None:
        raise ChatError(404, "Chat not found.")
    messages = conv.get("messages", [])
    if not since:
        return [dict(m) for m in messages]
    out: list[dict] = []
    seen = False
    for msg in messages:
        if seen:
            out.append(dict(msg))
            continue
        if msg.get("id") == since or msg.get("created_at") == since:
            seen = True
    if not seen:
        # ``since`` may be a timestamp: return everything newer.
        out = [dict(m) for m in messages
               if (m.get("created_at") or "") > since]
    return out


def assign(conv_id: str, staff_email: str) -> dict:
    with _LOCK:
        store = _load()
        for conv in store.get("conversations", []):
            if conv.get("id") == conv_id:
                conv["assigned_to"] = (staff_email or "").strip().lower()
                conv["updated_at"] = _now_iso()
                _save(store)
                return dict(conv)
    raise ChatError(404, "Chat not found.")


def close(conv_id: str) -> dict:
    with _LOCK:
        store = _load()
        for conv in store.get("conversations", []):
            if conv.get("id") == conv_id:
                if conv.get("status") == "closed":
                    raise ChatError(409, "This chat is already closed.")
                conv["status"] = "closed"
                conv["updated_at"] = _now_iso()
                _save(store)
                return dict(conv)
    raise ChatError(404, "Chat not found.")


def open_count() -> int:
    with _LOCK:
        return sum(1 for c in _load().get("conversations", [])
                   if c.get("status") == "open")


def agents_online() -> int:
    """Support agents online right now (staff with chat.reply whose
    presence heartbeat is fresh)."""
    try:
        from . import staff as staff_mod

        count = 0
        for member in staff_mod.list_members():
            if member.get("status") != "active":
                continue
            if not staff_mod.has_permission(member, "chat.reply"):
                continue
            if staff_mod.is_online(member):
                count += 1
        return count
    except Exception:  # noqa: BLE001 — presence must never break the status endpoint
        return 0
