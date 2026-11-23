"""Offers — server-side, admin-configurable price reductions.

An offer is defined and managed server-side only (this module's JSON
store, ``backend/data/offers.json``, editable from /handrika/offers):
the client never sends an amount, a discount or an offer id — it
sends only plan + billing + gateway, and order creation
(payments.py create_order) applies an active offer itself.

LAUNCH OFFER (the kinds implemented):
- ``first_yearly_month_free`` — "Buy one year, get the first months
  free". The discount is admin-editable: ``months_free`` (1–11,
  default 1). The first year costs the yearly total minus
  ``months_free`` x the monthly price — NOT a fixed 9x multiplier:
  with different yearly discounts per currency, 9x no longer holds
  (Studio Pro INR: 23,988 − 2,500 = 21,488; USD: 300 − 30 = 270).
- ``first_yearly_percent_off`` — "First yearly purchase, X% off".
  The discount is admin-editable: ``percent`` (1–90). The first year
  costs the yearly total x (1 − percent/100).
Both kinds apply to a FIRST yearly purchase only (never a renewal,
never a second yearly purchase — payments.py checks the subscription
history and the paid orders). Renewals stay at the standard yearly
price (the stored yearly total).

An offer is ACTIVE when it is enabled and its end date (ends_at,
null = no end) has not passed. The public endpoint GET /api/offers
returns only active offers, so the pricing page shows the badge
only while the offer is live.
"""
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

_DATA_DIR_ENV = os.environ.get("SHORTSAGE_OFFERS_DATA_DIR", "")
# None-aware form — never `Path(os.environ.get("X", "")) or fallback`
# (Path("") is truthy).
DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else Path(__file__).resolve().parent.parent / "data"
OFFERS_PATH = DATA_DIR / "offers.json"

# The launch offer: buy one year, get the first month free.
LAUNCH_OFFER_ID = "launch-first-month-free"


def _seed() -> list[dict]:
    return [{
        "id": LAUNCH_OFFER_ID,
        "name": "Launch offer — buy one year, get the first month free",
        "description": "Your first yearly purchase costs one monthly payment less: the first month is free.",
        "kind": "first_yearly_month_free",
        "months_free": 1,
        "percent": None,
        "enabled": True,
        "ends_at": None,
        "created_at": int(time.time()),
    }]


def validate_offer_fields(offer: dict) -> None:
    """The discount itself must be sane (admin-editable, so the
    server enforces it — a bad value is refused, never applied):
    months_free is a positive integer smaller than 12; percent is
    between 1 and 90. Raises ValueError with a plain message."""
    kind = str(offer.get("kind") or "")
    if kind == "first_yearly_month_free":
        months_free = offer.get("months_free", 1)
        if not isinstance(months_free, int) or isinstance(months_free, bool):
            raise ValueError("Months free must be a whole number of months.")
        if months_free < 1 or months_free > 11:
            raise ValueError("Months free must be between 1 and 11 — a whole year free is not an offer.")
    elif kind == "first_yearly_percent_off":
        percent = offer.get("percent")
        if percent is None or not isinstance(percent, (int, float)) or isinstance(percent, bool):
            raise ValueError("A percent-off offer needs a percent value.")
        if float(percent) < 1 or float(percent) > 90:
            raise ValueError("Percent off must be between 1 and 90.")
    elif kind:
        raise ValueError(f"Unknown offer kind: {kind}.")


def _load() -> list[dict]:
    if OFFERS_PATH.exists():
        try:
            data = json.loads(OFFERS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("offers"), list):
                offers = data["offers"]
                # Backfill: offers stored before the discount became
                # editable carry no months_free — they mean 1 month.
                changed = False
                for offer in offers:
                    if offer.get("kind") == "first_yearly_month_free" and offer.get("months_free") is None:
                        offer["months_free"] = 1
                        changed = True
                if changed:
                    _save(offers)
                return offers
        except (OSError, ValueError):
            pass
    offers = _seed()
    _save(offers)
    return offers


def _save(offers: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OFFERS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps({"offers": offers}, indent=2), encoding="utf-8")
    os.replace(tmp, OFFERS_PATH)


def _parse_ends_at(value: str | None) -> datetime | None:
    """Parse an ISO end date; None (or unparseable) means no end."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def is_active(offer: dict, now: datetime | None = None) -> bool:
    """Enabled and not past its end date."""
    if not offer.get("enabled"):
        return False
    ends_at = _parse_ends_at(offer.get("ends_at"))
    if ends_at is None:
        return True
    return (now or datetime.now(timezone.utc)) < ends_at


def list_offers() -> list[dict]:
    """All offers (admin view)."""
    return [dict(o) for o in _load()]


def active_offers() -> list[dict]:
    """Only the offers live right now (public view)."""
    return [o for o in _load() if is_active(o)]


def active_offer(kind: str) -> dict | None:
    """The live offer of a given kind, or None."""
    for offer in _load():
        if offer.get("kind") == kind and is_active(offer):
            return dict(offer)
    return None


def get_offer(offer_id: str) -> dict | None:
    for offer in _load():
        if offer.get("id") == offer_id:
            return dict(offer)
    return None


class OfferCreate(BaseModel):
    """Fields for creating an offer (POST /api/admin/offers)."""
    id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=500)
    kind: str = Field(default="first_yearly_month_free", min_length=1, max_length=80)
    # months_free (1–11) for first_yearly_month_free; percent (1–90)
    # for first_yearly_percent_off. Validated server-side in
    # validate_offer_fields() — a bad value is a 422, never applied.
    months_free: int | None = Field(default=None, ge=1, le=11)
    percent: float | None = Field(default=None, ge=1, le=90)
    enabled: bool = True
    ends_at: str | None = None


class OfferUpdate(BaseModel):
    """Fields an admin may change. All optional; only given fields
    update. ends_at null clears the end date (no end). months_free /
    percent change the discount itself — validated the same way."""
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=500)
    months_free: int | None = Field(default=None, ge=1, le=11)
    percent: float | None = Field(default=None, ge=1, le=90)
    enabled: bool | None = None
    ends_at: str | None = None


class Offer(BaseModel):
    """An offer as the API returns it."""
    id: str
    name: str
    description: str = ""
    kind: str
    months_free: int | None = None
    percent: float | None = None
    enabled: bool = True
    ends_at: str | None = None
    created_at: int = 0


def public_offer(offer: dict) -> dict:
    """The fields the public endpoint shows (no admin internals).
    months_free / percent ride along so the pricing page and the
    order summary can show the admin-set discount honestly."""
    return {
        "id": offer.get("id"),
        "name": offer.get("name"),
        "description": offer.get("description", ""),
        "kind": offer.get("kind"),
        "months_free": offer.get("months_free", 1) if offer.get("kind") == "first_yearly_month_free" else None,
        "percent": offer.get("percent"),
        "ends_at": offer.get("ends_at"),
    }


def create_offer(body: OfferCreate) -> dict:
    """Create an offer. A duplicate id is refused (ValueError).
    The discount value is validated (months_free 1–11, percent
    1–90) before anything is stored."""
    offers = _load()
    if any(o.get("id") == body.id for o in offers):
        raise ValueError(f"An offer with id '{body.id}' already exists.")
    offer = body.model_dump()
    if offer.get("kind") == "first_yearly_month_free" and offer.get("months_free") is None:
        offer["months_free"] = 1
    validate_offer_fields(offer)
    offer["created_at"] = int(time.time())
    offers.append(offer)
    _save(offers)
    return dict(offer)


def update_offer(offer_id: str, body: OfferUpdate) -> dict:
    """Update an offer. Unknown id raises ValueError. The discount
    value is re-validated on the merged record — a bad months_free
    or percent is refused and nothing is stored."""
    offers = _load()
    for offer in offers:
        if offer.get("id") == offer_id:
            patch = body.model_dump(exclude_unset=True)
            merged = dict(offer)
            merged.update(patch)
            validate_offer_fields(merged)
            offer.update(patch)
            _save(offers)
            return dict(offer)
    raise ValueError(f"Unknown offer: {offer_id}.")
