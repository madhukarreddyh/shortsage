"""Plan catalogue for ShortSage — admin-editable store.

Plans live in ``backend/data/plans.json`` (seeded from docs/PRICING.md).
GET /api/plans reads this same file, so public pricing updates the moment
an admin saves via PATCH /api/admin/plans/{slug}.

Rules enforced here:
- clips_per_video is capped at 20 for every plan. No video ever generates
  more than 20 clips, whatever the plan or the requested count.
- retention_days is nullable: null means Permanent (no auto-delete).
- retention_options lists the periods a user on that plan may pick.
- quality is the plan's MAX export resolution: every render is scaled
  to min(source, plan cap) for the chosen ratio — never upscaled
  beyond the source (user order 2026-11-23, real 4K, not fake).
  "Up to 4K" is a cap, never a promise; the multiplier follows the
  actual output (4K = 2x minutes, 2K = 1.5x, 1080p and below = 1x).
- watermark is forced ON for Starter and Creator, OFF for Studio Pro and
  Enterprise (see backend/app/watermark.py — burned into the pixels at
  render time, moving + tiled + logo in the opposite corner). Admins can
  toggle it per plan, but a user can never turn their own watermark off.
- billing is Monthly + Yearly for every paid plan. yearly_price_inr/usd are
  optional admin overrides (null = auto-calculated as monthly * 12 *
  (1 - yearly_discount_pct/100)). Default discount is 20%.
  yearly_enabled toggles the yearly option off per plan.
- enabled: an admin can disable a plan. A disabled plan stays LISTED
  on pricing/upgrade (greyed, "Disabled" badge) but blocks NEW
  payment orders with "This plan is disabled. Please choose another
  plan." (enforced in payments.py at order creation). Existing
  subscribers are never kicked off, and the admin set-user-plan
  override can still assign a disabled plan. Disabling Starter does
  NOT break signup: new users are auto-provisioned Starter by
  subscriptions.get_subscription() with no payment order involved.
"""
import json
import os
from pathlib import Path

from pydantic import AliasChoices, BaseModel, Field, computed_field

MAX_CLIPS_PER_VIDEO = 20

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
# Phase 6: tests point this at an isolated copy so a plan change in a
# test never touches the live plans.json. None-aware form — never
# `Path(os.environ.get("X", "")) or fallback` (Path("") is truthy).
PLANS_PATH = (
    Path(os.environ["SHORTSAGE_PLANS_FILE"])
    if os.environ.get("SHORTSAGE_PLANS_FILE")
    else DATA_DIR / "plans.json"
)

# Fallback seed if plans.json is ever deleted — mirrors docs/PRICING.md.
_SEED: list[dict] = [
    {"slug": "starter", "name": "Starter", "price_inr": 0, "price_usd": 0.0,
     "yearly_discount_pct": 20, "yearly_price_inr": None, "yearly_price_usd": None, "yearly_enabled": False,
     "minutes_monthly": 30, "clips_per_month": 10, "clips_per_video": 3,
     "max_duration_min": 15, "max_file_mb": 500, "storage_gb": 2,
     "retention_days": 7, "retention_options": [7],
     "quality": "720x1280", "watermark": True, "translation": False, "seats": 1,
     "enabled": True, "features": ["30 processing minutes / month", "10 clips / month, max 3 highlights per video"]},
    {"slug": "creator", "name": "Creator", "price_inr": 299, "price_usd": 4.99,
     "yearly_discount_pct": 20, "yearly_price_inr": None, "yearly_price_usd": None, "yearly_enabled": True,
     "minutes_monthly": 180, "clips_per_month": 60, "clips_per_video": 5,
     "max_duration_min": 30, "max_file_mb": 1024, "storage_gb": 10,
     "retention_days": 30, "retention_options": [7, 14, 30],
     "quality": "1080x1920", "watermark": True, "translation": False, "seats": 1,
     "enabled": True, "features": ["180 processing minutes / month", "60 clips / month, max 5 highlights per video"]},
    {"slug": "studio-pro", "name": "Studio Pro", "price_inr": 799, "price_usd": 12.99,
     "yearly_discount_pct": 20, "yearly_price_inr": None, "yearly_price_usd": None, "yearly_enabled": True,
     "minutes_monthly": 600, "clips_per_month": 200, "clips_per_video": 10,
     "max_duration_min": 60, "max_file_mb": 2048, "storage_gb": 50,
     "retention_days": 90, "retention_options": [30, 60, 90, None],
     "quality": "2160x3840", "watermark": False, "translation": True, "seats": 1,
     "enabled": True, "features": ["600 processing minutes / month", "200 clips / month, max 10 highlights per video"]},
    {"slug": "enterprise", "name": "Enterprise", "price_inr": 2499, "price_usd": 39.99,
     "yearly_discount_pct": 20, "yearly_price_inr": None, "yearly_price_usd": None, "yearly_enabled": True,
     "minutes_monthly": 2000, "clips_per_month": 1000000, "clips_per_video": 20,
     "max_duration_min": 120, "max_file_mb": 5120, "storage_gb": 200,
     "retention_days": None, "retention_options": [30, 60, 90, 180, None],
     "quality": "2160x3840", "watermark": False, "translation": True, "seats": 5,
     "enabled": True, "features": ["2,000 processing minutes / month", "Unlimited clips within minutes, max 20 highlights per video"]},
]


class Plan(BaseModel):
    slug: str
    name: str
    price_inr: int
    price_usd: float
    # Yearly billing: discount 0-50% (default 20). yearly_price_* are optional
    # admin overrides — null means auto: monthly * 12 * (1 - discount/100).
    yearly_discount_pct: int = Field(default=20, ge=0, le=50)
    yearly_price_inr: int | None = None
    yearly_price_usd: float | None = None
    yearly_enabled: bool = True
    minutes_monthly: int
    clips_per_month: int
    clips_per_video: int = Field(..., le=MAX_CLIPS_PER_VIDEO)
    max_duration_min: int
    max_file_mb: int
    storage_gb: int
    # Null = Permanent (no auto-delete).
    retention_days: int | None = None
    retention_options: list[int | None] = Field(default_factory=list)
    quality: str
    watermark: bool
    translation: bool
    # Live Watch (Phase 8): Studio Pro + Enterprise only in v1.
    live_watch: bool = False
    seats: int
    # Enable/disable (user order 2026-11-23): a disabled plan stays
    # LISTED on pricing/upgrade (greyed, "Disabled" badge) but blocks
    # NEW payment orders with "This plan is disabled. Please choose
    # another plan." Existing subscribers are never kicked off.
    # `is_active` is accepted as a deprecated alias so plans.json
    # files saved before the rename still load (enabled wins).
    enabled: bool = Field(default=True, validation_alias=AliasChoices("enabled", "is_active"))
    features: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_total_inr(self) -> int:
        if self.yearly_price_inr is not None:
            return self.yearly_price_inr
        return round(self.price_inr * 12 * (1 - self.yearly_discount_pct / 100))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_total_usd(self) -> float:
        if self.yearly_price_usd is not None:
            return self.yearly_price_usd
        return round(self.price_usd * 12 * (1 - self.yearly_discount_pct / 100), 2)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_monthly_inr(self) -> int:
        return round(self.yearly_total_inr / 12)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_monthly_usd(self) -> float:
        return round(self.yearly_total_usd / 12, 2)


class PlanCreate(BaseModel):
    """Fields for creating a plan (POST /api/admin/plans).

    Required: slug, name, monthly prices, minutes, clips, quality cap,
    storage, watermark. Yearly prices are optional admin overrides
    (null = auto from monthly x 12 with the discount). Everything else
    has a sensible default, mirroring the Starter seed. Prices and
    counts must be >= 0; a duplicate slug is refused by create_plan()
    (the endpoint answers 409).
    """
    slug: str
    name: str
    price_inr: int = Field(ge=0)
    price_usd: float = Field(ge=0)
    yearly_discount_pct: int = Field(default=20, ge=0, le=50)
    yearly_price_inr: int | None = Field(default=None, ge=0)
    yearly_price_usd: float | None = Field(default=None, ge=0)
    yearly_enabled: bool = True
    minutes_monthly: int = Field(ge=0)
    clips_per_month: int = Field(ge=0)
    clips_per_video: int = Field(default=3, ge=1, le=MAX_CLIPS_PER_VIDEO)
    max_duration_min: int = Field(default=15, ge=1)
    max_file_mb: int = Field(default=500, ge=1)
    storage_gb: int = Field(ge=0)
    retention_days: int | None = None
    retention_options: list[int | None] = Field(default_factory=list)
    quality: str
    watermark: bool
    translation: bool = False
    live_watch: bool = False
    seats: int = Field(default=1, ge=1)
    # New plans start enabled; `is_active` accepted as an alias.
    enabled: bool = Field(default=True, validation_alias=AliasChoices("enabled", "is_active"))
    features: list[str] = Field(default_factory=list)


class PlanUpdate(BaseModel):
    """Fields an admin may change. All optional; only given fields update."""
    name: str | None = None
    price_inr: int | None = Field(default=None, ge=0)
    price_usd: float | None = Field(default=None, ge=0)
    yearly_discount_pct: int | None = Field(default=None, ge=0, le=50)
    yearly_price_inr: int | None = Field(default=None, ge=0)
    yearly_price_usd: float | None = Field(default=None, ge=0)
    yearly_enabled: bool | None = None
    minutes_monthly: int | None = Field(default=None, ge=0)
    clips_per_month: int | None = Field(default=None, ge=0)
    clips_per_video: int | None = Field(default=None, ge=1, le=MAX_CLIPS_PER_VIDEO)
    max_duration_min: int | None = Field(default=None, ge=1)
    max_file_mb: int | None = Field(default=None, ge=1)
    storage_gb: int | None = Field(default=None, ge=0)
    retention_days: int | None = None
    retention_options: list[int | None] | None = None
    quality: str | None = None
    watermark: bool | None = None
    translation: bool | None = None
    live_watch: bool | None = None
    seats: int | None = Field(default=None, ge=1)
    # `is_active` accepted as a deprecated alias for the same flag.
    enabled: bool | None = Field(default=None, validation_alias=AliasChoices("enabled", "is_active"))
    features: list[str] | None = None


def _read_raw() -> list[dict]:
    if PLANS_PATH.exists():
        with open(PLANS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data["plans"] if isinstance(data, dict) else data
    return [dict(p) for p in _SEED]


def load_plans() -> list[Plan]:
    """Load all plans from the JSON store (re-seeds from fallback if missing)."""
    plans = [Plan(**p) for p in _read_raw()]
    return [p for p in plans if p.enabled] + [p for p in plans if not p.enabled]


def load_all_plans() -> list[Plan]:
    return [Plan(**p) for p in _read_raw()]


def get_plan(slug: str) -> Plan | None:
    for p in load_all_plans():
        if p.slug == slug:
            return p
    return None


def save_plans(plans: list[Plan]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "note": "Admin-editable plan store. See docs/PRICING.md.",
           "plans": [p.model_dump(exclude={"yearly_total_inr", "yearly_total_usd", "yearly_monthly_inr", "yearly_monthly_usd"}) for p in plans]}
    tmp = PLANS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, PLANS_PATH)


def create_plan(data: PlanCreate) -> Plan | None:
    """Create a plan. Returns None when the slug already exists
    (the endpoint answers 409); otherwise the created plan."""
    plans = load_all_plans()
    if any(p.slug == data.slug for p in plans):
        return None
    plan = Plan(**data.model_dump())
    plans.append(plan)
    save_plans(plans)
    return plan


def delete_plan(slug: str) -> Plan | None:
    """Delete a plan. Returns the deleted plan, or None when the slug
    is unknown. Callers must check subscribers FIRST — deleting a plan
    with subscribers is refused at the endpoint, never here."""
    plans = load_all_plans()
    for i, plan in enumerate(plans):
        if plan.slug == slug:
            removed = plans.pop(i)
            save_plans(plans)
            return removed
    return None


def update_plan(slug: str, update: PlanUpdate) -> Plan | None:
    plans = load_all_plans()
    for i, plan in enumerate(plans):
        if plan.slug != slug:
            continue
        changes = update.model_dump(exclude_unset=True)
        # retention_days is nullable — an explicit null means Permanent.
        merged = plan.model_dump()
        merged.update(changes)
        updated = Plan(**merged)
        plans[i] = updated
        save_plans(plans)
        return updated
    return None


def validate_clip_count(plan_slug: str, requested_clips: int) -> tuple[bool, str]:
    """Return (ok, message). Requested clips above the plan cap fail (422)."""
    plan = get_plan(plan_slug)
    if plan is None:
        return False, f"Unknown plan: {plan_slug}."
    if requested_clips < 1:
        return False, "Requested clips must be at least 1."
    if requested_clips > MAX_CLIPS_PER_VIDEO:
        return False, f"No video can generate more than {MAX_CLIPS_PER_VIDEO} clips."
    if requested_clips > plan.clips_per_video:
        return False, (
            f"Your {plan.name} plan allows max {plan.clips_per_video} clips per video "
            f"(you asked for {requested_clips}). Upgrade or request fewer clips."
        )
    return True, "OK"


# Backwards-compatible name used by Phase 1 code.
PLANS: list[Plan] = load_all_plans()
