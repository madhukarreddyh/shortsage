"""Per-user subscriptions for ShortSage (Phase 6 — server-only).

The user's plan is owned by the SERVER, never by the client. The
upload form used to send ``plan_slug`` and the server trusted it —
Phase 6 closes that hole: ``effective_plan(email)`` is the only
plan any gate, cap or price ever reads. A client-sent plan slug is
still validated (unknown slug -> 422) but never decides anything.

Storage: ``backend/data/subscriptions.json`` (env override
``SHORTSAGE_SUBSCRIPTIONS_DATA_DIR`` — the None-aware form, never
``Path(os.environ.get("X", "")) or fallback``: ``Path("")`` is
truthy). Every user auto-provisions on first access as Starter
(free). A paid plan is activated ONLY by a verified payment
(payments.py) or by an admin (POST /api/admin/users/{email}/plan).

Billing periods are calendar months (UTC): a monthly plan runs to
the end of the current month, a yearly plan to the end of the
month 12 months out. The credits ledger (credits.py) resets usage
on the same boundary.
"""
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .plans import Plan, get_plan

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_SUBSCRIPTIONS_DATA_DIR")
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
STORE_PATH = DATA_DIR / "subscriptions.json"
AUDIT_PATH = DATA_DIR / "credits_audit.log"

FREE_PLAN = "starter"

_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _period_end(start: datetime, months: int) -> datetime:
    """End of the month `months` after `start` (calendar months)."""
    year = start.year + (start.month - 1 + months) // 12
    month = (start.month - 1 + months) % 12 + 1
    # Last day of that month: first day of the next month minus 1s.
    if month == 12:
        nxt = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        nxt = datetime(year, month + 1, 1, tzinfo=timezone.utc)
    return nxt


def _empty_store() -> dict:
    return {"users": {}}


def _load() -> dict:
    if STORE_PATH.exists():
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("users"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return _empty_store()


def _save(store: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, STORE_PATH)


def _audit(event: str, email: str, detail: str) -> None:
    """Append-only audit line (JSON per line). Never contains secrets."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"ts": int(time.time()), "event": event, "email": email, "detail": detail})
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _new_record(plan_slug: str) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "plan_slug": plan_slug,
        "status": "active",
        "billing": "monthly",
        "period_start": now.isoformat(),
        "period_end": _period_end(now, 1).isoformat(),
        "gateway": None,
        "gateway_ref": None,
        "updated_at": _now_iso(),
        "history": [],
    }


def has_had_yearly(email: str) -> bool:
    """True when the user has ever held a yearly subscription — their
    current billing is yearly, or any entry in their plan history
    was yearly. Read-only: it never provisions a record. Used by the
    launch offer (payments.py): the first-month-free offer applies
    only to a FIRST yearly purchase, never to a renewal or a second
    yearly purchase."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        rec = store["users"].get(email)
    if not rec:
        return False
    if (rec.get("billing") or "").lower() == "yearly":
        return True
    return any((h.get("billing") or "").lower() == "yearly"
               for h in (rec.get("history") or []))


def get_subscription(email: str) -> dict:
    """The user's subscription record, auto-provisioning Starter on
    first access. Returns a copy — mutate via set_plan()."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        rec = store["users"].get(email)
        if rec is None:
            rec = _new_record(FREE_PLAN)
            store["users"][email] = rec
            _save(store)
        return json.loads(json.dumps(rec))


def effective_plan(email: str) -> Plan:
    """The plan that governs this user right now. Starter when the
    user has no paid subscription (or the stored plan vanished)."""
    sub = get_subscription(email)
    plan = get_plan(sub.get("plan_slug") or FREE_PLAN)
    if plan is None:
        plan = get_plan(FREE_PLAN)
    return plan  # type: ignore[return-value]


def set_plan(email: str, plan_slug: str, billing: str = "monthly",
             gateway: str | None = None, gateway_ref: str | None = None,
             actor: str = "payment") -> dict:
    """Activate a plan for a user (verified payment or admin). The
    billing period starts now: monthly -> end of this month, yearly
    -> end of the month 12 months out. Raises ValueError for an
    unknown plan or bad billing. A DISABLED plan can be assigned
    here on purpose: the disabled gate lives at payment-order
    creation (payments.py), so this stays usable as the admin
    override and for orders paid while the plan was enabled.
    The previous plan is kept in history. Audit-logged."""
    email = (email or "").strip().lower()
    plan = get_plan(plan_slug)
    if plan is None:
        raise ValueError(f"Unknown plan: {plan_slug}.")
    billing = (billing or "monthly").strip().lower()
    if billing not in ("monthly", "yearly"):
        raise ValueError("Billing must be 'monthly' or 'yearly'.")
    if billing == "yearly" and not plan.yearly_enabled:
        raise ValueError(f"The {plan.name} plan has no yearly billing.")
    months = 12 if billing == "yearly" else 1
    with _LOCK:
        store = _load()
        rec = store["users"].get(email) or _new_record(FREE_PLAN)
        now = datetime.now(timezone.utc)
        rec["history"].append({
            "plan_slug": rec.get("plan_slug"),
            "billing": rec.get("billing"),
            "ended_at": _now_iso(),
            "actor": actor,
        })
        rec["plan_slug"] = plan_slug
        rec["status"] = "active"
        rec["billing"] = billing
        rec["period_start"] = now.isoformat()
        rec["period_end"] = _period_end(now, months).isoformat()
        rec["gateway"] = gateway
        rec["gateway_ref"] = gateway_ref
        rec["updated_at"] = _now_iso()
        store["users"][email] = rec
        _save(store)
    _audit("plan_set", email, f"{plan_slug}/{billing} via {actor}")
    return json.loads(json.dumps(rec))


def extend_subscription(email: str, months: int, actor: str = "autopay") -> dict:
    """Extend a subscription by `months` calendar months (auto-pay
    renewal). The new period end is computed from the CURRENT period
    end — not from now — so an early renewal never eats remaining
    days; when the current period already ended, it extends from
    now instead. Plan, billing and gateway are untouched. History
    is kept. Raises ValueError for an unknown plan or bad months."""
    email = (email or "").strip().lower()
    if months not in (1, 12):
        raise ValueError("A renewal extends by 1 month (monthly) or 12 months (yearly).")
    with _LOCK:
        store = _load()
        rec = store["users"].get(email)
        if rec is None:
            raise ValueError(f"No subscription found for {email}.")
        now = datetime.now(timezone.utc)
        current_end = None
        try:
            current_end = datetime.fromisoformat(str(rec.get("period_end") or "").replace("Z", "+00:00"))
        except ValueError:
            current_end = None
        expired = current_end is None or current_end <= now
        base = now if expired else current_end
        new_end = _period_end(base, months)
        if expired:
            rec["period_start"] = now.isoformat()
        rec["period_end"] = new_end.isoformat()
        rec["status"] = "active"
        rec["updated_at"] = _now_iso()
        rec.setdefault("history", []).append({
            "plan_slug": rec.get("plan_slug"),
            "billing": rec.get("billing"),
            "ended_at": None,
            "actor": actor,
            "note": f"renewed +{months} month(s) to {new_end.isoformat()}",
        })
        store["users"][email] = rec
        _save(store)
    _audit("plan_extended", email, f"extended +{months} month(s) to {new_end.isoformat()} via {actor}")
    return json.loads(json.dumps(rec))


def cancel_to_free(email: str, actor: str = "admin") -> dict:
    """Drop a user back to the free plan immediately (used
    on cancellation / refund / admin action). History is kept."""
    email = (email or "").strip().lower()
    with _LOCK:
        store = _load()
        rec = store["users"].get(email) or _new_record(FREE_PLAN)
        rec["history"].append({
            "plan_slug": rec.get("plan_slug"),
            "billing": rec.get("billing"),
            "ended_at": _now_iso(),
            "actor": actor,
        })
        now = datetime.now(timezone.utc)
        rec["plan_slug"] = FREE_PLAN
        rec["status"] = "canceled"
        rec["billing"] = "monthly"
        rec["period_start"] = now.isoformat()
        rec["period_end"] = _period_end(now, 1).isoformat()
        rec["gateway"] = None
        rec["gateway_ref"] = None
        rec["updated_at"] = _now_iso()
        store["users"][email] = rec
        _save(store)
    _audit("plan_canceled", email, f"back to {FREE_PLAN} via {actor}")
    return json.loads(json.dumps(rec))


def list_subscriptions() -> list[dict]:
    """Admin view: every subscription record (newest update first)."""
    with _LOCK:
        store = _load()
        out = []
        for email, rec in store["users"].items():
            row = json.loads(json.dumps(rec))
            row["email"] = email
            out.append(row)
        return sorted(out, key=lambda r: r.get("updated_at") or "", reverse=True)
