"""Staff KYC — manual, admin-reviewed identity verification.

A staff member chooses ONE document (Aadhaar card, PAN card or
Driving Licence) and uploads its front photo, its back photo, a
live photo (selfie) and the real name exactly as on the document.
Until the admin APPROVES the KYC, the member's role features do not
work (they see "verification under review").

Security (hard rules):
- Document files are encrypted at rest with Fernet (the same key
  helper the connections module uses) and stored under
  ``backend/data/staff_kyc/<record-id>/``, outside every public or
  static path. They are NEVER served without an admin session, and
  serving them is audit-logged by the route.
- No document number or image value is ever printed, logged or
  returned. Records carry only the document type, the real name,
  the file sizes and the review state.
- Statuses: not_submitted -> pending -> under_review -> approved /
  rejected (with reason). A rejected member may submit again; a new
  submission puts them back under review.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import staff as staff_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_STAFF_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "staff_kyc.json"
KYC_DIR = DATA_DIR / "staff_kyc"

DOCUMENT_TYPES = ("aadhaar", "pan", "driving_licence")
DOCUMENT_LABELS = {
    "aadhaar": "Aadhaar card",
    "pan": "PAN card",
    "driving_licence": "Driving Licence",
}
ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_FILE_BYTES = 10 * 1024 * 1024

_LOCK = threading.RLock()


class KycError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_store() -> dict:
    return {"records": []}


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("records"), list):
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


def _fernet():
    from cryptography.fernet import Fernet

    from . import connections as connections_mod

    return Fernet(connections_mod.get_encryption_key(DATA_DIR))


def _encrypt_file(record_dir: Path, name: str, data: bytes,
                  content_type: str) -> dict:
    record_dir.mkdir(parents=True, exist_ok=True)
    path = record_dir / f"{name}.enc"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(_fernet().encrypt(data))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return {"stored": f"{name}.enc", "size": len(data),
            "content_type": content_type}


def _decrypt_file(record_dir: Path, name: str) -> bytes:
    path = record_dir / f"{name}.enc"
    return _fernet().decrypt(path.read_bytes())


def _validate_file(field: str, content_type: str | None, data: bytes) -> None:
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise KycError(422, f"{field} must be a JPG, PNG or WebP image.")
    if not data:
        raise KycError(422, f"{field} is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise KycError(422, f"{field} is too large (10 MB maximum).")


def _public(record: dict) -> dict:
    out = dict(record)
    out.pop("files", None)
    out["document_label"] = DOCUMENT_LABELS.get(record.get("document_type") or "", "")
    return out


def public_record(record: dict) -> dict:
    return _public(record)


def get_record(record_id: str) -> dict | None:
    with _LOCK:
        for rec in _load().get("records", []):
            if rec.get("id") == record_id:
                return dict(rec)
    return None


def get_record_for_member(email: str) -> dict | None:
    email = (email or "").strip().lower()
    with _LOCK:
        for rec in reversed(_load().get("records", [])):
            if (rec.get("email") or "").strip().lower() == email:
                return dict(rec)
    return None


def list_records(status: str | None = None) -> list[dict]:
    with _LOCK:
        records = [dict(r) for r in _load().get("records", [])]
    if status:
        records = [r for r in records if r.get("status") == status]
    return records


def submit(email: str, document_type: str, real_name: str,
           files: dict[str, tuple[str | None, bytes]]) -> dict:
    """Store one KYC submission. ``files`` maps front/back/live to
    (content_type, bytes). Returns the public record (no file data)."""
    email = (email or "").strip().lower()
    member = staff_mod.get_member(email)
    if member is None:
        raise KycError(404, "Staff member not found.")
    if document_type not in DOCUMENT_TYPES:
        raise KycError(422, "Choose Aadhaar card, PAN card or Driving Licence.")
    real_name = (real_name or "").strip()
    if not real_name:
        raise KycError(422, "Enter your real name exactly as on the document.")
    for field in ("front", "back", "live"):
        if field not in files:
            raise KycError(422, f"Upload the {field} photo.")
        content_type, data = files[field]
        _validate_file(field, content_type, data)
    record_id = f"kyc_{uuid.uuid4().hex[:12]}"
    record_dir = KYC_DIR / record_id
    stored: dict[str, dict] = {}
    for field in ("front", "back", "live"):
        content_type, data = files[field]
        stored[field] = _encrypt_file(record_dir, field, data,
                                      content_type or "image/jpeg")
    with _LOCK:
        store = _load()
        record = {
            "id": record_id,
            "email": email,
            "member_id": member.get("id"),
            "name": member.get("name"),
            "document_type": document_type,
            "real_name": real_name,
            "status": "pending",
            "reason": None,
            "files": stored,
            "created_at": _now_iso(),
            "reviewed_at": None,
            "reviewed_by": None,
        }
        store["records"].append(record)
        _save(store)
    staff_mod.set_kyc_status(email, "pending")
    return _public(record)


def mark_under_review(record_id: str, admin_email: str) -> dict:
    with _LOCK:
        store = _load()
        for rec in store.get("records", []):
            if rec.get("id") == record_id:
                if rec.get("status") not in ("pending", "under_review"):
                    raise KycError(409, "This KYC record is already decided.")
                rec["status"] = "under_review"
                _save(store)
                staff_mod.set_kyc_status(rec.get("email") or "", "under_review")
                return _public(rec)
    raise KycError(404, "KYC record not found.")


def review(record_id: str, approve: bool, admin_email: str,
           reason: str | None = None) -> dict:
    with _LOCK:
        store = _load()
        for rec in store.get("records", []):
            if rec.get("id") == record_id:
                if rec.get("status") in ("approved", "rejected"):
                    raise KycError(409, "This KYC record is already decided.")
                if not approve and not (reason or "").strip():
                    raise KycError(422, "Give a reason for rejecting the KYC.")
                rec["status"] = "approved" if approve else "rejected"
                rec["reason"] = (reason or "").strip() or None
                rec["reviewed_at"] = _now_iso()
                rec["reviewed_by"] = admin_email
                _save(store)
                staff_mod.set_kyc_status(
                    rec.get("email") or "",
                    "approved" if approve else "rejected")
                return _public(rec)
    raise KycError(404, "KYC record not found.")


def read_document(record_id: str, which: str) -> tuple[bytes, str]:
    """Decrypted document bytes + content type. Callers must have
    already checked the admin session; this function never serves
    anything on its own."""
    if which not in ("front", "back", "live"):
        raise KycError(422, "Unknown document photo.")
    rec = get_record(record_id)
    if rec is None:
        raise KycError(404, "KYC record not found.")
    files = rec.get("files") or {}
    if which not in files:
        raise KycError(404, "This photo is not stored.")
    try:
        data = _decrypt_file(KYC_DIR / record_id, which)
    except Exception as e:  # noqa: BLE001 — a corrupt file is a 404, never a leak
        raise KycError(404, "This photo could not be read.") from e
    content_type = ((rec.get("files") or {}).get(which) or {}).get("content_type") or "image/jpeg"
    return data, content_type
