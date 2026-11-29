"""Staff day-to-day work: shifts, attendance, leave, work reports,
activity log, internal complaints, and salary.

Shifts (exact times, user order 2026-11-28):
- General: 09:00–17:00, lunch 13:00–13:45
- Morning: 08:00–14:00
- Evening: 14:00–20:00
- Night: 20:00–08:00 (runs past midnight)
All times are Asia/Kolkata. Attendance is check-in / check-out per
shift: present, late (check-in more than 15 minutes after the shift
start), half-day (worked less than half the shift), absent (no
check-in at all — shown in the daily summary, never invented).

Leave: a member requests it, the admin (or a member with
leave.approve) approves or rejects it with a reason. The panel
shows who is on leave right now.

Reports: a member writes what they did — daily, weekly or monthly
(what was completed, what is pending and why). The admin and team
leads review them.

Salary: the Super Admin sets the monthly amount; HR / Financial
Manager (with salary.mark_paid) mark a month paid. A member sees
only their own salary. Amounts are never changed by the member.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import staff as staff_mod

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_STAFF_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "staff_work.json"

IST = ZoneInfo("Asia/Kolkata")
LATE_GRACE_MIN = 15
LEAVE_TYPES = ("sick", "casual", "earned", "other")
REPORT_KINDS = ("daily", "weekly", "monthly")

_LOCK = threading.RLock()


class WorkError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _join_items(value) -> str:
    """A report field may arrive as a list of lines or a plain string."""
    if isinstance(value, (list, tuple)):
        return "\n".join(str(x).strip() for x in value if str(x).strip())
    return (value or "").strip()


def _today_ist() -> datetime:
    return datetime.now(IST)


def _default_store() -> dict:
    return {"attendance": [], "leave": [], "reports": [],
            "activities": [], "complaints": [], "salaries": []}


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


def _shift_minutes(shift: str) -> tuple[int, int]:
    """(start, end) minutes from midnight for a shift. The night
    shift ends after midnight, so end < start means +24h."""
    info = staff_mod.SHIFTS[shift]
    start_h, start_m = (int(x) for x in info["start"].split(":"))
    end_h, end_m = (int(x) for x in info["end"].split(":"))
    return start_h * 60 + start_m, end_h * 60 + end_m


def _shift_length_min(shift: str) -> int:
    start, end = _shift_minutes(shift)
    if end <= start:
        end += 24 * 60
    return end - start


def shift_for_today(member: dict) -> dict | None:
    shift = member.get("shift")
    if not shift or shift not in staff_mod.SHIFTS:
        return None
    info = dict(staff_mod.SHIFTS[shift])
    info["id"] = shift
    return info


# --- activities ------------------------------------------------------------

def log_activity(email: str, action: str, detail: str = "") -> dict:
    email = (email or "").strip().lower()
    record = {"id": f"act_{uuid.uuid4().hex[:10]}", "email": email,
              "action": action, "detail": (detail or "")[:500],
              "created_at": _now_iso()}
    with _LOCK:
        store = _load()
        store.setdefault("activities", []).append(record)
        _save(store)
    return dict(record)


def list_activities(email: str | None = None, limit: int = 100) -> list[dict]:
    with _LOCK:
        rows = [dict(r) for r in _load().get("activities", [])]
    if email:
        email = email.strip().lower()
        rows = [r for r in rows if (r.get("email") or "").strip().lower() == email]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[: max(1, min(limit, 500))]


# --- attendance ------------------------------------------------------------

def _open_record(store: dict, email: str, date_str: str) -> dict | None:
    for rec in store.get("attendance", []):
        if (rec.get("email") == email and rec.get("date") == date_str
                and not rec.get("check_out")):
            return rec
    return None


def check_in(email: str, member: dict) -> dict:
    email = (email or "").strip().lower()
    shift = member.get("shift")
    if not shift or shift not in staff_mod.SHIFTS:
        raise WorkError(422, "No shift is assigned to you yet. Ask the admin to assign one.")
    now = _today_ist()
    date_str = now.strftime("%Y-%m-%d")
    with _LOCK:
        store = _load()
        if _open_record(store, email, date_str) is not None:
            raise WorkError(409, "You have already checked in today.")
        if any(r.get("email") == email and r.get("date") == date_str
               for r in store.get("attendance", [])):
            raise WorkError(409, "You have already checked in today.")
        start_min, _end = _shift_minutes(shift)
        now_min = now.hour * 60 + now.minute
        status = "late" if now_min > start_min + LATE_GRACE_MIN else "present"
        record = {
            "id": f"att_{uuid.uuid4().hex[:10]}",
            "email": email,
            "member_id": member.get("id"),
            "name": member.get("name"),
            "date": date_str,
            "shift": shift,
            "check_in": now.isoformat(),
            "check_out": None,
            "status": status,
            "minutes_worked": None,
        }
        store["attendance"].append(record)
        _save(store)
    log_activity(email, "check_in", f"Checked in ({shift}, {status}).")
    return dict(record)


def check_out(email: str) -> dict:
    email = (email or "").strip().lower()
    now = _today_ist()
    date_str = now.strftime("%Y-%m-%d")
    with _LOCK:
        store = _load()
        record = _open_record(store, email, date_str)
        if record is None:
            # A night shift started yesterday can still be open.
            yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
            record = _open_record(store, email, yesterday)
        if record is None:
            raise WorkError(409, "You have not checked in yet.")
        check_in_dt = datetime.fromisoformat(record["check_in"])
        minutes = int((now - check_in_dt).total_seconds() // 60)
        record["check_out"] = now.isoformat()
        record["minutes_worked"] = minutes
        half = _shift_length_min(record.get("shift") or "general") // 2
        if minutes < half:
            record["status"] = "half_day"
        _save(store)
    log_activity(email, "check_out", f"Checked out ({record['status']}, {minutes} minutes).")
    return dict(record)


def attendance_for(email: str, month: str | None = None) -> list[dict]:
    """One member's records, newest first. ``month`` is YYYY-MM."""
    email = (email or "").strip().lower()
    with _LOCK:
        rows = [dict(r) for r in _load().get("attendance", [])
                if (r.get("email") or "").strip().lower() == email]
    if month:
        rows = [r for r in rows if (r.get("date") or "").startswith(month)]
    rows.sort(key=lambda r: r.get("date") or "", reverse=True)
    return rows


def daily_summary(date_str: str | None = None) -> dict:
    """Attendance for one day: who checked in (with status) and who
    did not (absent). Absent is computed, never stored as a guess."""
    date_str = date_str or _today_ist().strftime("%Y-%m-%d")
    with _LOCK:
        rows = [dict(r) for r in _load().get("attendance", [])
                if r.get("date") == date_str]
    present_emails = {(r.get("email") or "").strip().lower() for r in rows}
    absent = []
    for member in staff_mod.list_members():
        if member.get("status") != "active":
            continue
        if (member.get("email") or "").strip().lower() not in present_emails:
            absent.append({"email": member.get("email"), "name": member.get("name"),
                           "shift": member.get("shift"), "status": "absent"})
    return {"date": date_str, "records": rows, "absent": absent}


def monthly_summary(email: str, month: str) -> dict:
    """Counts for one member in one month (YYYY-MM)."""
    rows = attendance_for(email, month)
    counts = {"present": 0, "late": 0, "half_day": 0, "absent": 0}
    for row in rows:
        status = row.get("status")
        if status in counts:
            counts[status] += 1
    total_minutes = sum(int(r.get("minutes_worked") or 0) for r in rows)
    return {"email": email, "month": month, "counts": counts,
            "days_recorded": len(rows), "minutes_worked": total_minutes,
            "records": rows}


# --- leave -----------------------------------------------------------------

def request_leave(email: str, from_date: str, to_date: str,
                  leave_type: str, reason: str) -> dict:
    email = (email or "").strip().lower()
    if leave_type not in LEAVE_TYPES:
        raise WorkError(422, "Leave type must be sick, casual, earned or other.")
    reason = (reason or "").strip()
    if not reason:
        raise WorkError(422, "Give a reason for the leave.")
    try:
        start = datetime.strptime(from_date, "%Y-%m-%d").date()
        end = datetime.strptime(to_date, "%Y-%m-%d").date()
    except ValueError as e:
        raise WorkError(422, "Dates must be YYYY-MM-DD.") from e
    if end < start:
        raise WorkError(422, "The end date cannot be before the start date.")
    if (end - start).days > 60:
        raise WorkError(422, "Leave cannot be longer than 60 days in one request.")
    member = staff_mod.get_member(email)
    if member is None:
        raise WorkError(404, "Staff member not found.")
    with _LOCK:
        store = _load()
        record = {
            "id": f"lv_{uuid.uuid4().hex[:10]}",
            "email": email,
            "member_id": member.get("id"),
            "name": member.get("name"),
            "from_date": from_date,
            "to_date": to_date,
            "leave_type": leave_type,
            "reason": reason,
            "status": "pending",
            "review_reason": None,
            "reviewed_at": None,
            "reviewed_by": None,
            "created_at": _now_iso(),
        }
        store["leave"].append(record)
        _save(store)
    log_activity(email, "leave_request", f"Leave {from_date} to {to_date} ({leave_type}).")
    return dict(record)


def list_leave(email: str | None = None, status: str | None = None) -> list[dict]:
    with _LOCK:
        rows = [dict(r) for r in _load().get("leave", [])]
    if email:
        email = email.strip().lower()
        rows = [r for r in rows if (r.get("email") or "").strip().lower() == email]
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


def review_leave(leave_id: str, approve: bool, admin_email: str,
                 reason: str | None = None) -> dict:
    with _LOCK:
        store = _load()
        for rec in store.get("leave", []):
            if rec.get("id") == leave_id:
                if rec.get("status") != "pending":
                    raise WorkError(409, "This leave request is already decided.")
                if not approve and not (reason or "").strip():
                    raise WorkError(422, "Give a reason for rejecting the leave.")
                rec["status"] = "approved" if approve else "rejected"
                rec["review_reason"] = (reason or "").strip() or None
                rec["reviewed_at"] = _now_iso()
                rec["reviewed_by"] = admin_email
                _save(store)
                log_activity(rec.get("email") or "", "leave_decided",
                             f"Leave {rec.get('from_date')} to {rec.get('to_date')}: {rec['status']}.")
                return dict(rec)
    raise WorkError(404, "Leave request not found.")


def on_leave_now(date_str: str | None = None) -> list[dict]:
    """Approved leave covering the given day (today by default)."""
    date_str = date_str or _today_ist().strftime("%Y-%m-%d")
    return [r for r in list_leave(status="approved")
            if r.get("from_date") <= date_str <= r.get("to_date")]


# --- work reports ------------------------------------------------------------

def submit_report(email: str, kind: str, period: str, completed: str,
                  pending_items: str = "", notes: str = "") -> dict:
    email = (email or "").strip().lower()
    if kind not in REPORT_KINDS:
        raise WorkError(422, "Report must be daily, weekly or monthly.")
    # The UI sends a list of finished items; a plain string is also
    # accepted. Joining first keeps a list from crashing .strip().
    if isinstance(completed, (list, tuple)):
        completed = "\n".join(str(x).strip() for x in completed if str(x).strip())
    completed = (completed or "").strip()
    if not completed:
        raise WorkError(422, "Write what you completed.")
    period = (period or "").strip()
    if not period:
        raise WorkError(422, "Say which day, week or month this report covers.")
    member = staff_mod.get_member(email)
    if member is None:
        raise WorkError(404, "Staff member not found.")
    with _LOCK:
        store = _load()
        record = {
            "id": f"rep_{uuid.uuid4().hex[:10]}",
            "email": email,
            "member_id": member.get("id"),
            "name": member.get("name"),
            "kind": kind,
            "period": period,
            "completed": completed,
            "pending": _join_items(pending_items),
            "notes": (notes or "").strip(),
            "status": "submitted",
            "review_comment": None,
            "reviewed_at": None,
            "reviewed_by": None,
            "created_at": _now_iso(),
        }
        store["reports"].append(record)
        _save(store)
    log_activity(email, "report_submit", f"{kind} report for {period}.")
    return dict(record)


def list_reports(email: str | None = None, kind: str | None = None) -> list[dict]:
    with _LOCK:
        rows = [dict(r) for r in _load().get("reports", [])]
    if email:
        email = email.strip().lower()
        rows = [r for r in rows if (r.get("email") or "").strip().lower() == email]
    if kind:
        rows = [r for r in rows if r.get("kind") == kind]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


def review_report(report_id: str, reviewer_email: str,
                  comment: str = "") -> dict:
    with _LOCK:
        store = _load()
        for rec in store.get("reports", []):
            if rec.get("id") == report_id:
                rec["status"] = "reviewed"
                rec["review_comment"] = (comment or "").strip()
                rec["reviewed_at"] = _now_iso()
                rec["reviewed_by"] = reviewer_email
                _save(store)
                return dict(rec)
    raise WorkError(404, "Report not found.")


# --- complaints --------------------------------------------------------------

def create_complaint(email: str, subject: str, message: str) -> dict:
    email = (email or "").strip().lower()
    subject = (subject or "").strip()
    message = (message or "").strip()
    if not subject:
        raise WorkError(422, "Enter a subject for the complaint.")
    if len(message) < 10:
        raise WorkError(422, "Describe the complaint (at least 10 characters).")
    member = staff_mod.get_member(email)
    if member is None:
        raise WorkError(404, "Staff member not found.")
    with _LOCK:
        store = _load()
        record = {
            "id": f"cmp_{uuid.uuid4().hex[:10]}",
            "email": email,
            "member_id": member.get("id"),
            "name": member.get("name"),
            "subject": subject,
            "message": message,
            "status": "open",
            "replies": [],
            "created_at": _now_iso(),
            "resolved_at": None,
            "resolved_by": None,
        }
        store["complaints"].append(record)
        _save(store)
    log_activity(email, "complaint", f"Complaint: {subject}.")
    return dict(record)


def list_complaints(email: str | None = None, status: str | None = None) -> list[dict]:
    with _LOCK:
        rows = [dict(r) for r in _load().get("complaints", [])]
    if email:
        email = email.strip().lower()
        rows = [r for r in rows if (r.get("email") or "").strip().lower() == email]
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


def reply_complaint(complaint_id: str, by_email: str, message: str) -> dict:
    message = (message or "").strip()
    if len(message) < 2:
        raise WorkError(422, "Write a reply.")
    with _LOCK:
        store = _load()
        for rec in store.get("complaints", []):
            if rec.get("id") == complaint_id:
                if rec.get("status") == "resolved":
                    raise WorkError(409, "This complaint is resolved. Open a new one for anything else.")
                rec.setdefault("replies", []).append({
                    "by": (by_email or "").strip().lower(),
                    "message": message, "created_at": _now_iso()})
                if rec.get("status") == "open":
                    rec["status"] = "in_progress"
                _save(store)
                return dict(rec)
    raise WorkError(404, "Complaint not found.")


def resolve_complaint(complaint_id: str, by_email: str) -> dict:
    with _LOCK:
        store = _load()
        for rec in store.get("complaints", []):
            if rec.get("id") == complaint_id:
                if rec.get("status") == "resolved":
                    raise WorkError(409, "This complaint is already resolved.")
                rec["status"] = "resolved"
                rec["resolved_at"] = _now_iso()
                rec["resolved_by"] = (by_email or "").strip().lower()
                _save(store)
                return dict(rec)
    raise WorkError(404, "Complaint not found.")


# --- salary ------------------------------------------------------------------

def set_salary(admin_email: str, email: str, month: str, amount: float) -> dict:
    """Set (or change) one member's monthly salary. Only the Super
    Admin calls this — amounts are never set by staff."""
    email = (email or "").strip().lower()
    month = (month or "").strip()
    try:
        datetime.strptime(month, "%Y-%m")
    except ValueError as e:
        raise WorkError(422, "Month must be YYYY-MM.") from e
    try:
        amount = float(amount)
    except (TypeError, ValueError) as e:
        raise WorkError(422, "Enter a salary amount.") from e
    if amount <= 0:
        raise WorkError(422, "The salary must be more than zero.")
    member = staff_mod.get_member(email)
    if member is None:
        raise WorkError(404, "Staff member not found.")
    with _LOCK:
        store = _load()
        for rec in store.get("salaries", []):
            if (rec.get("email") == email and rec.get("month") == month
                    and rec.get("status") == "unpaid"):
                rec["amount"] = amount
                rec["set_by"] = admin_email
                _save(store)
                return dict(rec)
        record = {
            "id": f"sal_{uuid.uuid4().hex[:10]}",
            "email": email,
            "member_id": member.get("id"),
            "name": member.get("name"),
            "role_id": member.get("role_id"),
            "month": month,
            "amount": amount,
            "currency": "INR",
            "status": "unpaid",
            "paid_date": None,
            "payment_method": None,
            "note": None,
            "set_by": admin_email,
            "paid_by": None,
            "created_at": _now_iso(),
        }
        store["salaries"].append(record)
        _save(store)
        return dict(record)


def mark_salary_paid(salary_id: str, by_email: str, method: str = "",
                     note: str = "") -> dict:
    with _LOCK:
        store = _load()
        for rec in store.get("salaries", []):
            if rec.get("id") == salary_id:
                if rec.get("status") == "paid":
                    raise WorkError(409, "This salary is already paid.")
                rec["status"] = "paid"
                rec["paid_date"] = _today_ist().strftime("%Y-%m-%d")
                rec["payment_method"] = (method or "").strip() or None
                rec["note"] = (note or "").strip() or None
                rec["paid_by"] = (by_email or "").strip().lower()
                _save(store)
                log_activity(rec.get("email") or "", "salary_paid",
                             f"Salary for {rec.get('month')} marked paid.")
                return dict(rec)
    raise WorkError(404, "Salary record not found.")


def list_salaries(email: str | None = None, month: str | None = None) -> list[dict]:
    with _LOCK:
        rows = [dict(r) for r in _load().get("salaries", [])]
    if email:
        email = email.strip().lower()
        rows = [r for r in rows if (r.get("email") or "").strip().lower() == email]
    if month:
        rows = [r for r in rows if r.get("month") == month]
    rows.sort(key=lambda r: (r.get("month") or "", r.get("email") or ""), reverse=True)
    return rows


def payslip(salary_id: str, email: str | None = None) -> dict:
    """Payslip data for one salary record. When ``email`` is given,
    the record must belong to that member (a member can only ever
    see their own payslip)."""
    with _LOCK:
        rows = [dict(r) for r in _load().get("salaries", [])]
    for rec in rows:
        if rec.get("id") == salary_id:
            if email and (rec.get("email") or "").strip().lower() != email.strip().lower():
                raise WorkError(404, "Payslip not found.")
            member = staff_mod.get_member(rec.get("email") or "")
            role = staff_mod.get_role((member or {}).get("role_id") or "") or {}
            return {**rec, "role_name": role.get("name") or "",
                    "member_name": (member or {}).get("name") or rec.get("name")}
    raise WorkError(404, "Payslip not found.")
