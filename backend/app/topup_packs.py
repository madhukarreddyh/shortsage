"""Top-up packs — one-off processing-minute packs (JSON store, NOT
a Postgres table — Supabase is auth only). A pack is bought once
(POST /api/billing/topup) and adds consumable minutes to the user's
top-up pool (credits.grant_topup): spending draws the monthly
allowance first and the pool only for the excess, and pool minutes
expire after the pack's valid_days. Prices are minor units and
come from this store — never hardcoded in the UI or in the
Razorpay top-up code.

Seed (user spec 2026-11-23, extended Task 3): three packs, valid
180 days, paid plans only (a Free user cannot buy a top-up; they
must upgrade first). The 60-minute pack stays at INR 29900 / USD
499 — that price is pinned by test_razorpay_billing.py (it
asserts amount_minor == 29900), so it is NOT raised to the
Task 3 brief's 39900 here; an admin can raise it via PATCH
/api/admin/topups/packs. The 150- and 400-minute packs use the
Task 3 brief prices (per-minute above Creator's plan rate).
"""
import json
import os
from pathlib import Path

from pydantic import BaseModel, Field

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
# None-aware form — never `Path(os.environ.get("X", "")) or fallback`
# (Path("") is truthy).
PACKS_PATH = (
    Path(os.environ["SHORTSAGE_TOPUP_PACKS_FILE"])
    if os.environ.get("SHORTSAGE_TOPUP_PACKS_FILE")
    else DATA_DIR / "topup_packs.json"
)

_SEED: list[dict] = [
    {"id": "topup-60", "name": "Top-up 60 minutes",
     "price_inr_paise": 29900, "price_usd_cents": 499,
     "minutes": 60, "valid_days": 180, "paid_plans_only": True,
     "is_active": True, "sort_order": 1},
    {"id": "topup-150", "name": "Top-up 150 minutes",
     "price_inr_paise": 89900, "price_usd_cents": 1299,
     "minutes": 150, "valid_days": 180, "paid_plans_only": True,
     "is_active": True, "sort_order": 2},
    {"id": "topup-400", "name": "Top-up 400 minutes",
     "price_inr_paise": 219900, "price_usd_cents": 2999,
     "minutes": 400, "valid_days": 180, "paid_plans_only": True,
     "is_active": True, "sort_order": 3},
]


class TopupPack(BaseModel):
    id: str
    name: str
    price_inr_paise: int = Field(ge=0)
    price_usd_cents: int = Field(ge=0)
    minutes: int = Field(ge=1)
    valid_days: int = Field(ge=1)
    paid_plans_only: bool = True
    is_active: bool = True
    sort_order: int = 0

    @property
    def validity_days(self) -> int:
        """Alias the Task 3 API uses (valid_days is the stored name)."""
        return int(self.valid_days)

    def price_minor(self, currency: str) -> int:
        """The pack price in minor units for a currency."""
        return int(self.price_inr_paise if (currency or "INR").upper() == "INR" else self.price_usd_cents)


def _read_raw() -> list[dict]:
    if PACKS_PATH.exists():
        with open(PACKS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data["packs"] if isinstance(data, dict) else data
    return [dict(p) for p in _SEED]


def seed_topup_packs() -> list[TopupPack]:
    """Idempotent seed: upsert by id — inserts missing packs, never
    overwrites an existing one, never duplicates. Returns all packs."""
    packs = load_packs()
    by_id = {p.id: p for p in packs}
    changed = False
    for seed in _SEED:
        if seed["id"] not in by_id:
            packs.append(TopupPack(**dict(seed)))
            changed = True
    if changed:
        save_packs(packs)
    return packs


def load_packs() -> list[TopupPack]:
    return [TopupPack(**p) for p in _read_raw()]


def get_pack(pack_id: str) -> TopupPack | None:
    for p in load_packs():
        if p.id == pack_id:
            return p
    return None


def save_packs(packs: list[TopupPack]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "note": "Top-up packs. Prices are minor units (paise/cents).",
               "packs": [p.model_dump() for p in packs]}
    tmp = PACKS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, PACKS_PATH)
