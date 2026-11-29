"""Bug bounty / responsible disclosure reports for ShortSage.

A visitor reports a security problem WITHOUT signing in. The report is
publicly submittable, server-validated and rate-limited (POST
/api/security/reports, "security-report" rule in rate_limits.py).
Reports are stored locally in ``backend/data/security_reports.json``.

Privacy rule (server-enforced): a reporter can NEVER see anyone else's
report. There is deliberately NO public read endpoint for reports —
not even by id (that would allow enumeration). The submit response
carries only the report id and a "we will contact you" message. The
admin panel lists and triages every report
(GET/PATCH /api/admin/security-reports).

Hall of fame: only reports the reporter consented to list, only
once fixed/rewarded, AND only when the admin marked the reward
"thanks" — appear on the public /security page, name/handle only,
never the report itself.

Reward (corrected 2026-11-28): there is NO formal bug bounty
program and NO promised payout. Per report, the admin alone
chooses one of three at their discretion — money (rupees),
processing minutes, or a public thanks. The public pages promise
no reward of any kind.
"""
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_SECURITY_REPORTS_DATA_DIR")
# None-aware form: never build a Path from a possibly-empty env
# value with an `or` fallback — an empty-string Path is truthy, so
# it would win over the fallback and resolve CWD-relative.
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
REPORTS_PATH = DATA_DIR / "security_reports.json"

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

SEVERITIES = ("critical", "high", "medium", "low")
REWARD_TYPES = ("money", "minutes", "thanks")
STATUSES = ("new", "triaging", "confirmed", "fixed", "rewarded", "declined")
# Forward-only triage chain; "declined" is allowed from any
# not-yet-terminal state. "rewarded" only follows "fixed" — a
# reward is for a fixed problem, never for an open one.
TRANSITIONS = {
    "new": {"triaging", "declined"},
    "triaging": {"confirmed", "declined"},
    "confirmed": {"fixed", "declined"},
    "fixed": {"rewarded", "declined"},
    "rewarded": set(),
    "declined": set(),
}

# Serialises load-append-save so two concurrent submissions cannot
# read the same rows and overwrite each other (lost report).
_SAVE_LOCK = threading.RLock()


class SecurityReportCreate(BaseModel):
    """One public report. Everything is validated server-side; the
    reporter needs no account and no login."""

    title: str = Field(min_length=5, max_length=200)
    description: str = Field(min_length=10, max_length=5000)
    steps: str = Field(min_length=10, max_length=5000)
    severity: str = Field(min_length=1, max_length=20)
    contact_email: str = Field(min_length=3, max_length=254)
    reporter_name: str | None = Field(default=None, max_length=100)
    hall_of_fame_consent: bool = False


class SecurityReport(BaseModel):
    id: str
    title: str
    description: str
    steps: str
    severity: str
    contact_email: str
    reporter_name: str | None = None
    hall_of_fame_consent: bool = False
    status: str = "new"  # new | triaging | confirmed | fixed | rewarded | declined
    admin_notes: str = ""
    reward_type: str | None = None  # money | minutes | thanks, admin's pick per report
    reward_amount: float | None = None  # rupees, for a money reward
    reward_minutes: int | None = None  # processing minutes, for a minutes reward
    created_at: int
    updated_at: int


class SecurityReportPatch(BaseModel):
    """Admin triage update. Every field optional; status changes are
    checked against TRANSITIONS."""

    status: str | None = Field(default=None, max_length=20)
    admin_notes: str | None = Field(default=None, max_length=5000)
    reward_type: str | None = Field(default=None, max_length=20)
    reward_amount: float | None = Field(default=None, ge=0)
    reward_minutes: int | None = Field(default=None, ge=0)


def _load() -> list[dict]:
    if REPORTS_PATH.exists():
        try:
            with open(REPORTS_PATH, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError):
            return []
    return []


def _save(rows: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Unique tmp name per save: a fixed ".tmp" suffix lets two
    # concurrent saves write the same temp file and corrupt each other.
    tmp = REPORTS_PATH.with_name(f".security_reports.{uuid.uuid4().hex}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2)
    os.replace(tmp, REPORTS_PATH)


def validate_create(body: SecurityReportCreate) -> tuple[bool, str]:
    """Extra validation beyond pydantic (severity allowlist, email shape)."""
    if body.severity.strip().lower() not in SEVERITIES:
        return False, "Severity must be critical, high, medium or low."
    if not _EMAIL_RE.match(body.contact_email.strip()):
        return False, "Enter a valid email address."
    if not body.title.strip() or not body.description.strip() or not body.steps.strip():
        return False, "Title, description and steps to reproduce are all required."
    return True, "OK"


def create_report(body: SecurityReportCreate) -> SecurityReport:
    """Save a new report with status "new". The reporter never sees
    the stored row back — only the id is returned to them."""
    now = int(time.time())
    row = SecurityReport(
        id=uuid.uuid4().hex[:12],
        title=body.title.strip(),
        description=body.description.strip(),
        steps=body.steps.strip(),
        severity=body.severity.strip().lower(),
        contact_email=body.contact_email.strip().lower(),
        reporter_name=(body.reporter_name or "").strip() or None,
        hall_of_fame_consent=bool(body.hall_of_fame_consent),
        status="new",
        admin_notes="",
        reward_type=None,
        reward_amount=None,
        reward_minutes=None,
        created_at=now,
        updated_at=now,
    )
    with _SAVE_LOCK:
        rows = _load()
        rows.append(row.model_dump())
        _save(rows)
    return row


def list_reports(status: str | None = None, severity: str | None = None) -> list[dict]:
    """Admin-only list, newest first. Filters are exact matches."""
    rows = sorted(_load(), key=lambda r: r.get("created_at") or 0, reverse=True)
    if status:
        rows = [r for r in rows if r.get("status") == status]
    if severity:
        rows = [r for r in rows if r.get("severity") == severity]
    return rows


def get_report(report_id: str) -> dict | None:
    for row in _load():
        if row.get("id") == report_id:
            return row
    return None


def update_report(report_id: str, patch: SecurityReportPatch) -> tuple[dict | None, str | None]:
    """Admin triage update. Returns (row, None) on success or
    (None, error message) when the id is unknown or the status
    change is not an allowed transition."""
    with _SAVE_LOCK:
        rows = _load()
        for i, row in enumerate(rows):
            if row.get("id") != report_id:
                continue
            if patch.status is not None:
                new_status = patch.status.strip().lower()
                if new_status not in STATUSES:
                    return None, "Unknown status."
                current = str(row.get("status") or "new")
                if new_status != current and new_status not in TRANSITIONS.get(current, set()):
                    return None, (
                        f"Cannot move a report from {current} to {new_status}.")
                row["status"] = new_status
            if patch.admin_notes is not None:
                row["admin_notes"] = patch.admin_notes.strip()
            if patch.reward_type is not None:
                reward_type = patch.reward_type.strip().lower()
                if reward_type not in REWARD_TYPES:
                    return None, "Reward must be money, minutes or thanks."
                row["reward_type"] = reward_type
            if patch.reward_amount is not None:
                row["reward_amount"] = patch.reward_amount
            if patch.reward_minutes is not None:
                row["reward_minutes"] = patch.reward_minutes
            row["updated_at"] = int(time.time())
            rows[i] = row
            _save(rows)
            return row, None
    return None, "Report not found."


def hall_of_fame() -> list[dict]:
    """Public hall of fame: name/handle ONLY, only for reports the
    reporter consented to list, only once the problem is fixed or
    rewarded, AND only when the admin marked the reward "thanks".
    A money or minutes reward never lists anyone. Never the report
    itself, never an email."""
    out = []
    for row in sorted(_load(), key=lambda r: r.get("updated_at") or 0, reverse=True):
        if not row.get("hall_of_fame_consent"):
            continue
        if row.get("status") not in ("fixed", "rewarded"):
            continue
        if (row.get("reward_type") or "").strip().lower() != "thanks":
            continue
        name = (row.get("reporter_name") or "").strip()
        if not name:
            continue
        out.append({"name": name, "severity": row.get("severity"),
                    "status": row.get("status")})
    return out


def security_txt() -> str:
    """The /.well-known/security.txt body. The contact address comes
    from the admin settings (support email), with the public
    support address as the fallback — never hardcoded per report."""
    try:
        from . import user_bans as user_bans_mod

        contact = user_bans_mod.get_support_contact()
    except Exception:  # noqa: BLE001 — a settings failure must not break the file
        contact = "shortsage.app@gmail.com"
    lines = [
        f"Contact: mailto:{contact}",
        "Expires: 2027-11-28T00:00:00.000Z",
        "Preferred-Languages: en",
        "Policy: https://shortsage.vercel.app/security",
    ]
    return "\n".join(lines) + "\n"


def notify_admin_of_report(report: SecurityReport) -> None:
    """Best-effort in-app admin notification. Never raises — a
    failed notification must never break the report form."""
    title = f"New security report: {report.title} ({report.severity})"
    body = (f"Severity: {report.severity}\n"
            f"From: {report.reporter_name or 'Anonymous researcher'} "
            f"<{report.contact_email}>\n\n{report.description}")
    try:
        from . import notifications as notifications_mod

        notifications_mod.notify_admin(
            "security_report", title, body,
            link="/handrika/security-reports")
    except Exception:  # noqa: BLE001 — in-app notify must not break the form
        pass
