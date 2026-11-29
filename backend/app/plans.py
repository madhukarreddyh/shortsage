"""Plan catalogue for ShortSage — admin-editable store.

Plans live in ``backend/data/plans.json`` (JSON store, NOT a Postgres
table — Supabase is auth only). GET /api/plans reads this same file,
so public pricing updates the moment an admin saves via
PATCH /api/admin/plans/{slug}. The seed below is idempotent: it
upserts by slug (insert-if-missing), so running it twice never
duplicates a plan and never overwrites an admin edit.

SCHEMA (user spec 2026-11-23 — the definitive plans setup):
- Identity: slug, name, pricing_mode ("fixed" | "contact"),
  is_active, sort_order, is_popular.
- Prices are MINOR units, per currency: price_monthly_inr_paise,
  price_yearly_total_inr_paise, price_monthly_usd_cents,
  price_yearly_total_usd_cents. The yearly per-month equivalent and
  the "Save X%" badge are DERIVED on the server from the stored
  totals (never hardcoded, never a single discount for both
  currencies): equiv = total / 12; save% = (monthly - equiv) /
  monthly, rounded. Studio Pro: INR 20% (2,500 -> 1,999), USD 17%
  (30 -> 25). yearly_discount_pct is only the AUTO discount used
  when no yearly total is stored.
- Limits: weekly_minutes (the ONLY minute limit), max_video_minutes,
  max_upload_mb, storage_gb, retention_days (null = custom/permanent).
- Weekly usage limit (2026-11-23, usage_limits.py): weekly_minutes
  (None = custom/unlimited, e.g. Business) plus
  hidden_max_clips_per_project (default 20, admin-only, NEVER in a
  public response). The week is 7 days from the user's billing date
  (never Monday). The retired columns daily_minutes,
  processing_minutes_per_month, max_clips_per_video,
  max_clips_per_month stay in the stored records but are unused and
  are stripped from every public response.
- Fair-use safety limits (2026-11-23, usage_limits.py):
  safety_max_clips_per_project (20), safety_max_clips_per_day
  (60), safety_max_concurrent_jobs (1; Studio Pro 2),
  safety_max_rerenders_per_clip_per_day (10),
  safety_max_render_seconds_per_day (Free 600, Creator 1800,
  Studio Pro 7200). All safety values and the hidden clip cap are
  admin-only and never appear in any public API response.
- Quality — TWO fields, deliberately separate (4K settled 2026-11-23:
  "keep 4K quality, hide the text"):
  * ``quality`` ("720x1280" / "1080x1920" / "2160x3840") is the
    RENDER cap — Studio Pro/Business render up to 2160 (true 4K
    from real 4K sources, 2x minute multiplier), exactly as before.
  * ``max_export_height`` (720 or 1080) is the DISPLAY height — no
    user-facing plan display ever prints a label above 1080p, and
    the literal "4K" / "2160p" never appears. The 1080 display
    value NEVER caps rendering.
- Flags: watermark (forced ON for Free), translation_enabled,
  priority_queue, caption_editing, srt_download, live_watch.
- Razorpay: razorpay_plan_id_monthly / razorpay_plan_id_yearly are
  stored here by the "Sync to Razorpay" admin action; Razorpay plan
  amounts cannot be edited, so a price change creates a NEW
  Razorpay plan and existing subscribers keep their current price
  until they change plans.
- retention_days is nullable: null means custom/permanent (no
  auto-delete). retention_options lists the periods a user on that
  plan may pick.
- pricing_mode "contact" (Business) has no list price: public_view()
  nulls its prices out, the card shows "Custom pricing", the button
  goes to the contact form, and checkout is refused server-side
  (payments.py). Limits for Business are custom per customer —
  the admin sets per-user overrides (see user_limits.py).
- is_popular: exactly one plan may carry this flag (enforced in
  update_plan()); the pricing pages read it for the "Most popular"
  badge instead of a hardcoded slug.
- is_active: a disabled plan stays LISTED on pricing/upgrade
  (greyed, "Disabled" badge) but blocks NEW payment orders with
  "This plan is disabled. Please choose another plan." (enforced in
  payments.py at order creation). Existing subscribers are never
  kicked off, and the admin set-user-plan override can still assign
  a disabled plan. Disabling Free does NOT break signup: new users
  are auto-provisioned Free by subscriptions.get_subscription()
  with no payment order involved.
- A stored yearly total must be positive and below 12x the monthly
  price (validated in validate_yearly_totals() — a yearly total at
  or above 12x monthly is refused with a clear error).
"""
import json
import logging
import os
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field, computed_field

_logger = logging.getLogger(__name__)

MAX_CLIPS_PER_VIDEO = 20
MAX_EXPORT_HEIGHTS = (720, 1080)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
# Phase 6: tests point this at an isolated copy so a plan change in a
# test never touches the live plans.json. None-aware form — never
# `Path(os.environ.get("X", "")) or fallback` (Path("") is truthy).
PLANS_PATH = (
    Path(os.environ["SHORTSAGE_PLANS_FILE"])
    if os.environ.get("SHORTSAGE_PLANS_FILE")
    else DATA_DIR / "plans.json"
)

# Fallback seed — mirrors the user spec (2026-11-23). Prices are
# minor units (paise / cents). Slugs keep the existing values
# (starter = Free, studio-pro, enterprise = Business) because
# subscriptions, tests and the Razorpay sync all key on them.
_SEED: list[dict] = [
    {"slug": "starter", "name": "Free", "pricing_mode": "fixed",
     "is_active": True, "sort_order": 1, "is_popular": False,
     "price_monthly_inr_paise": 0, "price_yearly_total_inr_paise": None,
     "price_monthly_usd_cents": 0, "price_yearly_total_usd_cents": None,
     "yearly_discount_pct": 16.6667, "yearly_enabled": False,
     "processing_minutes_per_month": 30, "max_clips_per_video": 3,
     "max_clips_per_month": 10, "max_video_minutes": 10,
     "daily_minutes": 10, "weekly_minutes": 20,
     "hidden_max_clips_per_project": 20,
     "safety_max_clips_per_project": 20, "safety_max_clips_per_day": 60,
     "safety_max_concurrent_jobs": 1, "safety_max_rerenders_per_clip_per_day": 10,
     "safety_max_render_seconds_per_day": 600,
     "max_upload_mb": 500, "max_export_height": 720,
     "quality": "720x1280", "watermark": True, "storage_gb": 2,
     "retention_days": 7, "retention_options": [7],
     "translation_enabled": False, "priority_queue": False,
     "caption_editing": False, "srt_download": False,
     "razorpay_plan_id_monthly": None, "razorpay_plan_id_yearly": None,
     "live_watch": False, "seats": 1,
     "auto_post_enabled": False,
     "scheduler_enabled": False,
     "max_scheduled_posts": 0,
     "face_tracking_enabled": False,
     "broll_enabled": False,
     "brandkit_max_logos": 0, "brandkit_max_fonts": 0,
     "brandkit_max_templates": 0, "brandkit_intro_outro": False,
     "features": ["20 processing minutes / week"]},
    {"slug": "creator", "name": "Creator", "pricing_mode": "fixed",
     "is_active": True, "sort_order": 2, "is_popular": False,
     "price_monthly_inr_paise": 79900, "price_yearly_total_inr_paise": 766800,
     "price_monthly_usd_cents": 1200, "price_yearly_total_usd_cents": 12000,
     "yearly_discount_pct": 16.6667, "yearly_enabled": True,
     "processing_minutes_per_month": 150, "max_clips_per_video": 5,
     "max_clips_per_month": 50, "max_video_minutes": 30,
     "daily_minutes": 30, "weekly_minutes": 90,
     "hidden_max_clips_per_project": 20,
     "safety_max_clips_per_project": 20, "safety_max_clips_per_day": 60,
     "safety_max_concurrent_jobs": 1, "safety_max_rerenders_per_clip_per_day": 10,
     "safety_max_render_seconds_per_day": 1800,
     "max_upload_mb": 1024, "max_export_height": 1080,
     "quality": "1080x1920", "watermark": False, "storage_gb": 10,
     "retention_days": 30, "retention_options": [7, 14, 30],
     "translation_enabled": False, "priority_queue": False,
     "caption_editing": True, "srt_download": True,
     "razorpay_plan_id_monthly": None, "razorpay_plan_id_yearly": None,
     "live_watch": False, "seats": 2,
     "auto_post_enabled": True,
     "scheduler_enabled": True,
     "max_scheduled_posts": 10,
     "face_tracking_enabled": False,
     "broll_enabled": False,
     "brandkit_max_logos": 1, "brandkit_max_fonts": 2,
     "brandkit_max_templates": 3, "brandkit_intro_outro": True,
     "features": ["90 processing minutes / week"]},
    {"slug": "studio-pro", "name": "Studio Pro", "pricing_mode": "fixed",
     "is_active": True, "sort_order": 3, "is_popular": True,
     "price_monthly_inr_paise": 250000, "price_yearly_total_inr_paise": 2398800,
     "price_monthly_usd_cents": 3000, "price_yearly_total_usd_cents": 30000,
     "yearly_discount_pct": 16.6667, "yearly_enabled": True,
     "processing_minutes_per_month": 1000, "max_clips_per_video": 10,
     "max_clips_per_month": 300, "max_video_minutes": 60,
     "daily_minutes": 100, "weekly_minutes": 350,
     "hidden_max_clips_per_project": 20,
     "safety_max_clips_per_project": 20, "safety_max_clips_per_day": 60,
     "safety_max_concurrent_jobs": 2, "safety_max_rerenders_per_clip_per_day": 10,
     "safety_max_render_seconds_per_day": 7200,
     "max_upload_mb": 2048, "max_export_height": 1080,
     "quality": "2160x3840", "watermark": False, "storage_gb": 50,
     "retention_days": 90, "retention_options": [30, 60, 90, None],
     "translation_enabled": True, "priority_queue": True,
     "caption_editing": True, "srt_download": True,
     "razorpay_plan_id_monthly": None, "razorpay_plan_id_yearly": None,
     "live_watch": True, "seats": 5,
     "auto_post_enabled": True,
     "scheduler_enabled": True,
     "max_scheduled_posts": 50,
     "face_tracking_enabled": True,
     "broll_enabled": True,
     "brandkit_max_logos": 3, "brandkit_max_fonts": 5,
     "brandkit_max_templates": 10, "brandkit_intro_outro": True,
     "features": ["350 processing minutes / week"]},
    {"slug": "enterprise", "name": "Business", "pricing_mode": "contact",
     "is_active": True, "sort_order": 4, "is_popular": False,
     "price_monthly_inr_paise": None, "price_yearly_total_inr_paise": None,
     "price_monthly_usd_cents": None, "price_yearly_total_usd_cents": None,
     "yearly_discount_pct": 16.6667, "yearly_enabled": True,
     "processing_minutes_per_month": 2000, "max_clips_per_video": 20,
     "max_clips_per_month": 1000000, "max_video_minutes": 120,
     "daily_minutes": None, "weekly_minutes": None,
     "hidden_max_clips_per_project": 20,
     "safety_max_clips_per_project": 20, "safety_max_clips_per_day": 60,
     "safety_max_concurrent_jobs": 2, "safety_max_rerenders_per_clip_per_day": 10,
     "safety_max_render_seconds_per_day": None,
     "max_upload_mb": 5120, "max_export_height": 1080,
     "quality": "2160x3840", "watermark": False, "storage_gb": 200,
     "retention_days": None, "retention_options": [30, 60, 90, 180, None],
     "translation_enabled": True, "priority_queue": True,
     "caption_editing": True, "srt_download": True,
     "razorpay_plan_id_monthly": None, "razorpay_plan_id_yearly": None,
     "live_watch": True, "seats": None,
     "auto_post_enabled": True,
     "scheduler_enabled": True,
     "max_scheduled_posts": None,
     "face_tracking_enabled": True,
     "broll_enabled": True,
     "brandkit_max_logos": 10, "brandkit_max_fonts": 10,
     "brandkit_max_templates": 100, "brandkit_intro_outro": True,
     "features": ["Custom processing minutes / week"]},
]

# Computed fields (derived, never stored) — excluded from save_plans().
_COMPUTED_EXCLUDE = {
    "price_yearly_monthly_equiv_inr_paise", "price_yearly_monthly_equiv_usd_cents",
    "yearly_total_inr", "yearly_total_usd", "yearly_monthly_inr", "yearly_monthly_usd",
    "yearly_discount_pct_inr", "yearly_discount_pct_usd", "save_pct_inr", "save_pct_usd",
}


# Daily/weekly + safety defaults per slug (2026-11-23 spec).
# Business (enterprise) is custom: daily/weekly/render-seconds are
# None, meaning "admin sets per-user overrides" (unlimited until
# an override or a plan value is set). Unknown slugs fall back to
# the Free values.
_LIMIT_DEFAULTS: dict[str, dict] = {
    "starter": {"daily_minutes": 10, "weekly_minutes": 20, "auto_post_enabled": False, "scheduler_enabled": False, "max_scheduled_posts": 0,
                "face_tracking_enabled": False,
                "broll_enabled": False,
                "brandkit_max_logos": 0, "brandkit_max_fonts": 0,
                "brandkit_max_templates": 0, "brandkit_intro_outro": False,
                "hidden_max_clips_per_project": 20,
                "safety_max_clips_per_project": 20, "safety_max_clips_per_day": 60,
                "safety_max_concurrent_jobs": 1, "safety_max_rerenders_per_clip_per_day": 10,
                "safety_max_render_seconds_per_day": 600},
    "creator": {"daily_minutes": 30, "weekly_minutes": 90, "auto_post_enabled": True, "scheduler_enabled": True, "max_scheduled_posts": 10,
                "face_tracking_enabled": False,
                "broll_enabled": False,
                "brandkit_max_logos": 1, "brandkit_max_fonts": 2,
                "brandkit_max_templates": 3, "brandkit_intro_outro": True,
                "hidden_max_clips_per_project": 20,
                "safety_max_clips_per_project": 20, "safety_max_clips_per_day": 60,
                "safety_max_concurrent_jobs": 1, "safety_max_rerenders_per_clip_per_day": 10,
                "safety_max_render_seconds_per_day": 1800},
    "studio-pro": {"daily_minutes": 100, "weekly_minutes": 350, "auto_post_enabled": True, "scheduler_enabled": True, "max_scheduled_posts": 50,
                   "face_tracking_enabled": True,
                   "broll_enabled": True,
                   "brandkit_max_logos": 3, "brandkit_max_fonts": 5,
                   "brandkit_max_templates": 10, "brandkit_intro_outro": True,
                   "hidden_max_clips_per_project": 20,
                   "safety_max_clips_per_project": 20, "safety_max_clips_per_day": 60,
                   "safety_max_concurrent_jobs": 2, "safety_max_rerenders_per_clip_per_day": 10,
                   "safety_max_render_seconds_per_day": 7200},
    "enterprise": {"daily_minutes": None, "weekly_minutes": None, "auto_post_enabled": True, "scheduler_enabled": True, "max_scheduled_posts": None,
                   "face_tracking_enabled": True,
                   "broll_enabled": True,
                   "brandkit_max_logos": 10, "brandkit_max_fonts": 10,
                   "brandkit_max_templates": 100, "brandkit_intro_outro": True,
                   "hidden_max_clips_per_project": 20,
                   "safety_max_clips_per_project": 20, "safety_max_clips_per_day": 60,
                   "safety_max_concurrent_jobs": 2, "safety_max_rerenders_per_clip_per_day": 10,
                   "safety_max_render_seconds_per_day": None},
}


# Seats per slug (Phase 7 team workspaces, 2026-11-25): Free 1,
# Creator 2, Studio Pro 5, Business unlimited (None).
_SEAT_SEED: dict[str, int | None] = {
    s["slug"]: s.get("seats", 1) for s in _SEED
}

# Seat values BEFORE the Phase 7 fix (every plan seeded 1 except
# Business at 5). seed_plans() migrates a stored value to the new
# spec ONLY when it still equals the old spec value — an
# admin-customised value (anything else) is left untouched.
_SEAT_SEED_PREVIOUS: dict[str, int | None] = {
    "starter": 1, "creator": 1, "studio-pro": 1, "enterprise": 5,
}


def _migrate_plan_dict(raw: dict) -> dict:
    """Translate a plan record stored under the OLD schema (major
    units, old field names) to the new schema. Old prices were major
    units (₹399 / $5.99) — the new fields are minor units, so the
    values are multiplied by 100 on the way in. New-shape records
    pass through untouched. This is what lets the live plans.json
    (written before the rename) load without a manual migration."""
    d = dict(raw)
    if "price_monthly_inr_paise" not in d and d.get("price_inr") is not None:
        d["price_monthly_inr_paise"] = int(round(float(d["price_inr"]) * 100))
    if "price_monthly_usd_cents" not in d and d.get("price_usd") is not None:
        d["price_monthly_usd_cents"] = int(round(float(d["price_usd"]) * 100))
    if "price_yearly_total_inr_paise" not in d and d.get("yearly_price_inr") is not None:
        d["price_yearly_total_inr_paise"] = int(round(float(d["yearly_price_inr"]) * 100))
    if "price_yearly_total_usd_cents" not in d and d.get("yearly_price_usd") is not None:
        d["price_yearly_total_usd_cents"] = int(round(float(d["yearly_price_usd"]) * 100))
    if "processing_minutes_per_month" not in d and "minutes_monthly" in d:
        d["processing_minutes_per_month"] = d["minutes_monthly"]
    if "max_clips_per_video" not in d and "clips_per_video" in d:
        d["max_clips_per_video"] = d["clips_per_video"]
    if "max_clips_per_month" not in d and "clips_per_month" in d:
        d["max_clips_per_month"] = d["clips_per_month"]
    if "max_video_minutes" not in d and "max_duration_min" in d:
        d["max_video_minutes"] = d["max_duration_min"]
    if "max_upload_mb" not in d and "max_file_mb" in d:
        d["max_upload_mb"] = d["max_file_mb"]
    if "translation_enabled" not in d and "translation" in d:
        d["translation_enabled"] = d["translation"]
    if "is_active" not in d and "enabled" in d:
        d["is_active"] = d["enabled"]
    if "is_popular" not in d and "most_popular" in d:
        d["is_popular"] = d["most_popular"]
    # Daily/weekly + safety limits (2026-11-23): fill from the
    # per-slug defaults when a stored plan predates them. Present
    # values (including an explicit None for Business) are never
    # overwritten — an admin edit always wins over the default.
    _defaults = _LIMIT_DEFAULTS.get(d.get("slug") or "", _LIMIT_DEFAULTS["starter"])
    for _key, _value in _defaults.items():
        if _key not in d:
            d[_key] = _value
    # Seats (Phase 7 team workspaces, 2026-11-25): a plan written
    # before `seats` existed gets the new per-slug seed value;
    # unknown slugs get 1. A stored value (including an explicit
    # null = unlimited) is never overwritten here — the seed
    # migration in seed_plans() is what moves old spec values.
    if "seats" not in d:
        d["seats"] = _SEAT_SEED.get(d.get("slug") or "", 1)
    if "max_export_height" not in d and d.get("quality"):
        # Old quality string ("720x1280" / "1080x1920" / "2160x3840"):
        # the DISPLAY height is the short side, capped at 1080.
        try:
            w = int(str(d["quality"]).lower().split("x")[0])
            d["max_export_height"] = 720 if w <= 720 else 1080
        except (ValueError, IndexError):
            d["max_export_height"] = 1080
    return d


class Plan(BaseModel):
    slug: str
    name: str
    pricing_mode: Literal["fixed", "contact"] = "fixed"
    # `enabled` is the pre-rename name; `is_active` is the spec name.
    is_active: bool = Field(default=True, validation_alias=AliasChoices("is_active", "enabled"))
    sort_order: int = 0
    # `most_popular` is the pre-rename name; `is_popular` is the spec name.
    is_popular: bool = Field(default=False, validation_alias=AliasChoices("is_popular", "most_popular"))
    # Prices are MINOR units (paise / cents). None = no price
    # (contact plans). A fixed plan always carries numbers.
    price_monthly_inr_paise: int | None = Field(default=None, ge=0)
    price_yearly_total_inr_paise: int | None = Field(default=None, ge=0)
    price_monthly_usd_cents: int | None = Field(default=None, ge=0)
    price_yearly_total_usd_cents: int | None = Field(default=None, ge=0)
    # AUTO yearly discount (%), used only when no yearly total is
    # stored for a currency. It can never represent both currencies
    # — displays use save_pct_inr / save_pct_usd below.
    yearly_discount_pct: float = Field(default=16.6667, ge=0, le=50)
    yearly_enabled: bool = True
    processing_minutes_per_month: int = Field(ge=0)
    max_clips_per_video: int = Field(le=MAX_CLIPS_PER_VIDEO)
    max_clips_per_month: int = Field(ge=0)
    max_video_minutes: int = Field(ge=1)
    # Daily/weekly usage limits (2026-11-23). None = custom /
    # unlimited (Business) — the admin sets per-user overrides.
    # These are the limits usage_limits.py enforces; the monthly
    # columns above are NOT used by that system.
    daily_minutes: int | None = Field(default=None, ge=0)
    weekly_minutes: int | None = Field(default=None, ge=0)
    # Admin-only hidden clip cap — NEVER in a public response.
    hidden_max_clips_per_project: int = Field(default=20, ge=1)
    # Fair-use safety limits (admin-only, never public).
    safety_max_clips_per_project: int = Field(default=20, ge=1)
    safety_max_clips_per_day: int = Field(default=60, ge=0)
    safety_max_concurrent_jobs: int = Field(default=1, ge=1)
    safety_max_rerenders_per_clip_per_day: int = Field(default=10, ge=0)
    safety_max_render_seconds_per_day: int | None = Field(default=None, ge=0)
    max_upload_mb: int = Field(ge=1)
    # DISPLAY height only (720 or 1080). The RENDER cap is `quality`
    # below — a display value of 1080 never caps rendering.
    max_export_height: int = Field(default=1080)
    # RENDER cap ("720x1280" / "1080x1920" / "2160x3840") — 4K stays
    # for Studio Pro / Business (see the module docstring).
    quality: str = "1080x1920"
    watermark: bool = True
    storage_gb: int = Field(ge=0)
    # Null = custom / Permanent (no auto-delete).
    retention_days: int | None = None
    retention_options: list[int | None] = Field(default_factory=list)
    translation_enabled: bool = False
    priority_queue: bool = False
    caption_editing: bool = False
    srt_download: bool = False
    razorpay_plan_id_monthly: str | None = None
    razorpay_plan_id_yearly: str | None = None
    razorpay_plan_id_monthly_usd: str | None = None
    razorpay_plan_id_yearly_usd: str | None = None
    live_watch: bool = False
    seats: int | None = Field(default=1, ge=1)
    # YouTube auto-post (Phase 2): Creator and above can publish a
    # rendered clip to their own YouTube account; Free cannot.
    auto_post_enabled: bool = False
    # Scheduler (Phase 3): Creator and above can schedule posts;
    # max_scheduled_posts caps how many future posts a user may have
    # queued at once (None = no cap, Business). Free cannot schedule.
    scheduler_enabled: bool = False
    max_scheduled_posts: int | None = 0
    # Smart reframe (Phase 4): Studio Pro and above get face
    # tracking — the tracked crop that follows the speaker. Free
    # and Creator render with the centre crop instead.
    face_tracking_enabled: bool = False
    # Stock B-roll (Phase 5): Studio Pro and above can overlay
    # stock footage inserts on a clip. Free and Creator cannot.
    broll_enabled: bool = False
    # Brand kit (Phase 6): per-plan caps for custom logos, fonts and
    # saved templates, plus whether intro/outro clips are allowed.
    # Free gets 0/0/0/False — the ShortSage watermark is forced ON
    # for Free, so a custom logo would conflict with it.
    brandkit_max_logos: int = Field(default=0, ge=0)
    brandkit_max_fonts: int = Field(default=0, ge=0)
    brandkit_max_templates: int = Field(default=0, ge=0)
    brandkit_intro_outro: bool = False
    features: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def price_yearly_monthly_equiv_inr_paise(self) -> int | None:
        """Yearly per-month equivalent (INR paise) = total / 12."""
        if self.price_yearly_total_inr_paise is None:
            return None
        return int(round(self.price_yearly_total_inr_paise / 12))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def price_yearly_monthly_equiv_usd_cents(self) -> int | None:
        """Yearly per-month equivalent (USD cents) = total / 12."""
        if self.price_yearly_total_usd_cents is None:
            return None
        return int(round(self.price_yearly_total_usd_cents / 12))

    def _yearly_total_major(self, currency: str) -> float | None:
        """Yearly total in major units for a currency: the stored
        total when present, else monthly x 12 x (1 - auto discount)."""
        if currency == "INR":
            if self.price_yearly_total_inr_paise is not None:
                return self.price_yearly_total_inr_paise / 100
            if self.price_monthly_inr_paise is None:
                return None
            return round(self.price_monthly_inr_paise / 100 * 12 * (1 - self.yearly_discount_pct / 100), 2)
        if self.price_yearly_total_usd_cents is not None:
            return self.price_yearly_total_usd_cents / 100
        if self.price_monthly_usd_cents is None:
            return None
        return round(self.price_monthly_usd_cents / 100 * 12 * (1 - self.yearly_discount_pct / 100), 2)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_total_inr(self) -> float | None:
        return self._yearly_total_major("INR")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_total_usd(self) -> float | None:
        return self._yearly_total_major("USD")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_monthly_inr(self) -> float | None:
        total = self._yearly_total_major("INR")
        return None if total is None else round(total / 12, 2)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_monthly_usd(self) -> float | None:
        total = self._yearly_total_major("USD")
        return None if total is None else round(total / 12, 2)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_discount_pct_inr(self) -> float | None:
        """Yearly discount for INR, derived from the STORED yearly
        total — never from the single auto discount."""
        return _derived_discount(self.price_monthly_inr_paise, self.price_yearly_total_inr_paise)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def yearly_discount_pct_usd(self) -> float | None:
        """Yearly discount for USD, derived from the STORED yearly
        total (see above)."""
        return _derived_discount(self.price_monthly_usd_cents, self.price_yearly_total_usd_cents)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def save_pct_inr(self) -> int | None:
        """The "Save X%" badge for INR, calculated on the server
        from the real prices: (monthly - yearly_equiv) / monthly,
        rounded. None when there is no yearly billing or no price."""
        return _save_pct(self.price_monthly_inr_paise, self.price_yearly_monthly_equiv_inr_paise)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def save_pct_usd(self) -> int | None:
        """The "Save X%" badge for USD (see above)."""
        return _save_pct(self.price_monthly_usd_cents, self.price_yearly_monthly_equiv_usd_cents)

    def public_view(self) -> "Plan":
        """The plan as the public API shows it. A "contact" plan has
        no list price: its monthly/yearly prices are nulled out so
        the pricing pages (and any API reader) never see a price to
        advertise or charge. Fixed plans are returned unchanged.
        The admin endpoints never use this — they return the stored
        plan with the admin's anchor prices."""
        if self.pricing_mode != "contact":
            return self
        return self.model_copy(update={
            "price_monthly_inr_paise": None, "price_yearly_total_inr_paise": None,
            "price_monthly_usd_cents": None, "price_yearly_total_usd_cents": None,
        })


def _derived_discount(monthly_minor: int | None, yearly_total_minor: int | None) -> float | None:
    """Discount % implied by a stored yearly total: (1 - total /
    (monthly x 12)) x 100, rounded to 4 decimals. None when the
    inputs are missing or the monthly price is zero (free plan)."""
    if monthly_minor is None or yearly_total_minor is None:
        return None
    if monthly_minor <= 0:
        return None
    return round((1 - float(yearly_total_minor) / (float(monthly_minor) * 12)) * 100, 4)


def _save_pct(monthly_minor: int | None, yearly_equiv_minor: int | None) -> int | None:
    """The badge percent: (monthly - yearly_equiv) / monthly,
    rounded to a whole percent. None when there is no price or no
    yearly equivalent (free plan, contact plan, yearly off)."""
    if monthly_minor is None or yearly_equiv_minor is None:
        return None
    if monthly_minor <= 0:
        return None
    return int(round((float(monthly_minor) - float(yearly_equiv_minor)) / float(monthly_minor) * 100))


def validate_yearly_totals(plan: "Plan") -> None:
    """A STORED yearly total (price_yearly_total_* — the admin-entered
    value) must be positive and BELOW 12x the monthly price — a yearly
    total at or above 12x monthly is not a discount at all, it is a
    nonsense value, refused with a clear error. The auto-computed
    total (no stored total) is by construction 12x monthly at a 0%
    discount and below it otherwise, so it is never checked here.
    max_export_height must be 720 or 1080. Raises ValueError."""
    for currency, monthly, stored in (
        ("INR", plan.price_monthly_inr_paise, plan.price_yearly_total_inr_paise),
        ("USD", plan.price_monthly_usd_cents, plan.price_yearly_total_usd_cents),
    ):
        if stored is None or int(stored) == 0:
            continue
        if int(stored) <= 0:
            raise ValueError(f"The yearly total ({currency}) must be above zero.")
        if monthly is not None and int(monthly) > 0 and int(stored) >= int(monthly) * 12:
            monthly_major = int(monthly) / 100
            raise ValueError(
                f"The yearly total ({currency}) must be below 12 months at the monthly price "
                f"({monthly_major * 12:g} {currency}) — a yearly plan is a discount, not a surcharge.")
    if plan.max_export_height not in MAX_EXPORT_HEIGHTS:
        raise ValueError(f"Max export height must be 720 or 1080, not {plan.max_export_height}.")
    # A yearly total on a free plan makes no sense either.
    if (plan.price_monthly_inr_paise in (0, None) and plan.price_monthly_usd_cents in (0, None)) and (
        plan.price_yearly_total_inr_paise not in (0, None) or plan.price_yearly_total_usd_cents not in (0, None)
    ):
        raise ValueError("A free plan has no yearly total — remove the yearly prices.")


def validate_limit_hierarchy(weekly_minutes, max_video_minutes) -> None:
    """The limit rule (2026-11-23, weekly-only): weekly >= max video
    length. None means unlimited / custom (Business) and skips the
    check. A plan that breaks it is self-contradictory — its
    headline "videos up to X minutes" could never fit inside one
    week's allowance — so plan saves are refused with a clear
    error. Raises ValueError. NOTE: this is enforced on PLAN saves
    only. Per-user overrides are deliberately NOT rejected here:
    overrides are the admin's fine-grained control (and the test
    suites' way to simulate tiny limits), and a too-small override
    is caught at job time by the pre-job check in usage_limits.py,
    which blocks the job with the exact reason and the fix. Legacy
    plans that already break the rule are logged, never crashed,
    by check_limit_hierarchy_all() below."""
    if (weekly_minutes is not None and max_video_minutes is not None
            and float(weekly_minutes) < float(max_video_minutes)):
        raise ValueError("Weekly limit must be at least the maximum video length.")


def _plan_hierarchy_error(plan: "Plan") -> str | None:
    """The hierarchy error for one loaded plan, or None when it is
    consistent. Used by the startup check (logging only)."""
    try:
        validate_limit_hierarchy(plan.weekly_minutes, plan.max_video_minutes)
    except ValueError as e:
        return str(e)
    return None


def check_limit_hierarchy_all() -> list[dict]:
    """Startup / migration check: log (never raise, never crash)
    every stored plan that breaks the limit hierarchy — legacy data
    written before the rule existed. Returns the violations found
    as [{slug, error}]."""
    violations: list[dict] = []
    for plan in load_all_plans():
        error = _plan_hierarchy_error(plan)
        if error is not None:
            violations.append({"slug": plan.slug, "error": error})
            _logger.warning("Plan %s breaks the limit hierarchy: %s", plan.slug, error)
    return violations


class PlanCreate(BaseModel):
    """Fields for creating a plan (POST /api/admin/plans). Prices are
    minor units (paise / cents). A duplicate slug is refused by
    create_plan() (the endpoint answers 409)."""
    slug: str
    name: str
    pricing_mode: Literal["fixed", "contact"] = "fixed"
    is_active: bool = Field(default=True, validation_alias=AliasChoices("is_active", "enabled"))
    sort_order: int = 0
    is_popular: bool = Field(default=False, validation_alias=AliasChoices("is_popular", "most_popular"))
    price_monthly_inr_paise: int | None = Field(default=None, ge=0)
    price_yearly_total_inr_paise: int | None = Field(default=None, ge=0)
    price_monthly_usd_cents: int | None = Field(default=None, ge=0)
    price_yearly_total_usd_cents: int | None = Field(default=None, ge=0)
    yearly_discount_pct: float = Field(default=16.6667, ge=0, le=50)
    yearly_enabled: bool = True
    processing_minutes_per_month: int = Field(ge=0)
    max_clips_per_video: int = Field(default=3, ge=1, le=MAX_CLIPS_PER_VIDEO)
    max_clips_per_month: int = Field(ge=0)
    max_video_minutes: int = Field(default=15, ge=1)
    daily_minutes: int | None = Field(default=None, ge=0)
    weekly_minutes: int | None = Field(default=None, ge=0)
    hidden_max_clips_per_project: int = Field(default=20, ge=1)
    safety_max_clips_per_project: int = Field(default=20, ge=1)
    safety_max_clips_per_day: int = Field(default=60, ge=0)
    safety_max_concurrent_jobs: int = Field(default=1, ge=1)
    safety_max_rerenders_per_clip_per_day: int = Field(default=10, ge=0)
    safety_max_render_seconds_per_day: int | None = Field(default=None, ge=0)
    max_upload_mb: int = Field(default=500, ge=1)
    max_export_height: int = Field(default=1080)
    quality: str = "1080x1920"
    watermark: bool = True
    storage_gb: int = Field(ge=0)
    retention_days: int | None = None
    retention_options: list[int | None] = Field(default_factory=list)
    translation_enabled: bool = False
    priority_queue: bool = False
    caption_editing: bool = False
    srt_download: bool = False
    razorpay_plan_id_monthly: str | None = None
    razorpay_plan_id_yearly: str | None = None
    razorpay_plan_id_monthly_usd: str | None = None
    razorpay_plan_id_yearly_usd: str | None = None
    live_watch: bool = False
    seats: int | None = Field(default=1, ge=1)
    auto_post_enabled: bool = False
    face_tracking_enabled: bool = False
    broll_enabled: bool = False
    brandkit_max_logos: int = Field(default=0, ge=0)
    brandkit_max_fonts: int = Field(default=0, ge=0)
    brandkit_max_templates: int = Field(default=0, ge=0)
    brandkit_intro_outro: bool = False
    features: list[str] = Field(default_factory=list)


class PlanUpdate(BaseModel):
    """Fields an admin may change. All optional; only given fields update."""
    name: str | None = None
    pricing_mode: Literal["fixed", "contact"] | None = None
    is_active: bool | None = Field(default=None, validation_alias=AliasChoices("is_active", "enabled"))
    sort_order: int | None = None
    is_popular: bool | None = Field(default=None, validation_alias=AliasChoices("is_popular", "most_popular"))
    price_monthly_inr_paise: int | None = Field(default=None, ge=0)
    price_yearly_total_inr_paise: int | None = Field(default=None, ge=0)
    price_monthly_usd_cents: int | None = Field(default=None, ge=0)
    price_yearly_total_usd_cents: int | None = Field(default=None, ge=0)
    yearly_discount_pct: float | None = Field(default=None, ge=0, le=50)
    yearly_enabled: bool | None = None
    processing_minutes_per_month: int | None = Field(default=None, ge=0)
    max_clips_per_video: int | None = Field(default=None, ge=1, le=MAX_CLIPS_PER_VIDEO)
    max_clips_per_month: int | None = Field(default=None, ge=0)
    max_video_minutes: int | None = Field(default=None, ge=1)
    daily_minutes: int | None = Field(default=None, ge=0)
    weekly_minutes: int | None = Field(default=None, ge=0)
    hidden_max_clips_per_project: int | None = Field(default=None, ge=1)
    safety_max_clips_per_project: int | None = Field(default=None, ge=1)
    safety_max_clips_per_day: int | None = Field(default=None, ge=0)
    safety_max_concurrent_jobs: int | None = Field(default=None, ge=1)
    safety_max_rerenders_per_clip_per_day: int | None = Field(default=None, ge=0)
    safety_max_render_seconds_per_day: int | None = Field(default=None, ge=0)
    max_upload_mb: int | None = Field(default=None, ge=1)
    max_export_height: int | None = None
    quality: str | None = None
    watermark: bool | None = None
    storage_gb: int | None = Field(default=None, ge=0)
    retention_days: int | None = None
    retention_options: list[int | None] | None = None
    translation_enabled: bool | None = None
    priority_queue: bool | None = None
    caption_editing: bool | None = None
    srt_download: bool | None = None
    razorpay_plan_id_monthly: str | None = None
    razorpay_plan_id_yearly: str | None = None
    razorpay_plan_id_monthly_usd: str | None = None
    razorpay_plan_id_yearly_usd: str | None = None
    live_watch: bool | None = None
    seats: int | None = Field(default=None, ge=1)
    auto_post_enabled: bool | None = None
    scheduler_enabled: bool | None = None
    max_scheduled_posts: int | None = Field(default=None, ge=0)
    face_tracking_enabled: bool | None = None
    broll_enabled: bool | None = None
    brandkit_max_logos: int | None = Field(default=None, ge=0)
    brandkit_max_fonts: int | None = Field(default=None, ge=0)
    brandkit_max_templates: int | None = Field(default=None, ge=0)
    brandkit_intro_outro: bool | None = None
    features: list[str] | None = None


def _read_raw() -> list[dict]:
    if PLANS_PATH.exists():
        with open(PLANS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        raw = data["plans"] if isinstance(data, dict) else data
        return [_migrate_plan_dict(p) for p in raw]
    return [dict(p) for p in _SEED]


# Limit values BEFORE the 2026-11-23 fix (owner: Creator at
# 40/week — 160/month — was too low). seed_plans() migrates a
# stored value to the new spec ONLY when it still equals the old
# spec value — an admin-customised value (anything else) is left
# untouched, so re-seeding never overwrites an admin edit.
_LIMIT_SEED_PREVIOUS: dict[str, dict] = {
    "starter": {"max_video_minutes": 15, "daily_minutes": 10, "weekly_minutes": 15,
                "features_minutes": "30 processing minutes / month"},
    "creator": {"max_video_minutes": 30, "daily_minutes": 15, "weekly_minutes": 40,
                "features_minutes": "150 processing minutes / month"},
    "studio-pro": {"max_video_minutes": 60, "daily_minutes": 60, "weekly_minutes": 250,
                   "features_minutes": "1,000 processing minutes / month"},
}


def seed_plans() -> list[Plan]:
    """Idempotent seed: upsert the spec plans by slug. Plans that
    already exist are left untouched (an admin edit is never
    overwritten by re-seeding); missing slugs are inserted from the
    seed. PLUS the 2026-11-23 limit migration: a stored limit that
    still equals the OLD spec value is moved to the new spec value
    (starter 10/10/20, creator 30/30/90, studio-pro 60/100/350 for
    max_video/daily/weekly); any other stored value is an admin
    choice and is kept. Running it twice creates no duplicates and
    changes nothing the second time. Returns all plans sorted by
    sort_order."""
    plans = load_all_plans()
    by_slug = {p.slug: p for p in plans}
    changed = False
    _seed_by_slug = {s["slug"]: s for s in _SEED}
    for seed in _SEED:
        if seed["slug"] not in by_slug:
            plans.append(Plan(**_migrate_plan_dict(dict(seed))))
            changed = True
    # Limit migration (old spec -> new spec, per field, only when
    # the stored value is still exactly the old spec value).
    # Seat migration (Phase 7, 2026-11-25) runs for EVERY plan in
    # the same loop — enterprise has no _LIMIT_SEED_PREVIOUS entry,
    # so the seat check must not sit behind that guard.
    for i, plan in enumerate(plans):
        previous = _LIMIT_SEED_PREVIOUS.get(plan.slug)
        seed = _seed_by_slug.get(plan.slug)
        merged = plan.model_dump(exclude=_COMPUTED_EXCLUDE)
        plan_changed = False
        # Seat migration (Phase 7, 2026-11-25): a stored seats value
        # that still equals the OLD spec value moves to the new spec
        # value (creator 1 -> 2, studio-pro 1 -> 5, enterprise
        # 5 -> None, starter 1 -> 1 no change). Any other stored
        # value is an admin choice and is kept untouched.
        _prev_seats = _SEAT_SEED_PREVIOUS.get(plan.slug)
        _new_seats = _SEAT_SEED.get(plan.slug, 1)
        if (_prev_seats is not None and merged.get("seats") == _prev_seats
                and merged.get("seats") != _new_seats):
            merged["seats"] = _new_seats
            plan_changed = True
        if previous is None or seed is None:
            if plan_changed:
                plans[i] = Plan(**merged)
                changed = True
            continue
        for field in ("max_video_minutes", "daily_minutes", "weekly_minutes"):
            if merged.get(field) == previous.get(field) and merged.get(field) != seed.get(field):
                merged[field] = seed[field]
                plan_changed = True
        old_features_line = previous.get("features_minutes")
        if old_features_line and old_features_line in (merged.get("features") or []):
            new_lines = [f for f in (seed.get("features") or [])
                         if f.endswith("processing minutes / day") or f.endswith("processing minutes / week")]
            merged["features"] = [f for f in merged["features"] if f != old_features_line]
            for line in new_lines:
                if line not in merged["features"]:
                    merged["features"].insert(0, line)
            plan_changed = True
        if plan_changed:
            plans[i] = Plan(**merged)
            changed = True
    plans.sort(key=lambda p: (p.sort_order, p.slug))
    if changed:
        save_plans(plans)
    return plans


def load_plans() -> list[Plan]:
    """Load all plans from the JSON store (re-seeds from fallback if missing)."""
    plans = [Plan(**p) for p in _read_raw()]
    plans.sort(key=lambda p: (p.sort_order, p.slug))
    return [p for p in plans if p.is_active] + [p for p in plans if not p.is_active]


# The hierarchy check runs once per process, on the first plan load
# (see check_limit_hierarchy_all): it only LOGS legacy violations,
# it never blocks loading.
_HIERARCHY_CHECKED = False


def load_all_plans() -> list[Plan]:
    global _HIERARCHY_CHECKED
    plans = [Plan(**p) for p in _read_raw()]
    plans.sort(key=lambda p: (p.sort_order, p.slug))
    if not _HIERARCHY_CHECKED:
        _HIERARCHY_CHECKED = True
        for plan in plans:
            error = _plan_hierarchy_error(plan)
            if error is not None:
                _logger.warning("Plan %s breaks the limit hierarchy: %s", plan.slug, error)
    return plans


def get_plan(slug: str) -> Plan | None:
    for p in load_all_plans():
        if p.slug == slug:
            return p
    return None


def save_plans(plans: list[Plan]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"version": 2, "note": "Admin-editable plan store. Prices are minor units (paise/cents). See docs/PRICING.md.",
           "plans": [p.model_dump(exclude=_COMPUTED_EXCLUDE) for p in plans]}
    tmp = PLANS_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, PLANS_PATH)


def create_plan(data: PlanCreate) -> Plan | None:
    """Create a plan. Returns None when the slug already exists
    (the endpoint answers 409); otherwise the created plan.
    A stored yearly total outside the valid range is refused
    (ValueError — the endpoint answers 422)."""
    plans = load_all_plans()
    if any(p.slug == data.slug for p in plans):
        return None
    plan = Plan(**data.model_dump())
    validate_yearly_totals(plan)
    validate_limit_hierarchy(plan.weekly_minutes, plan.max_video_minutes)
    plans.append(plan)
    # Most popular is exclusive — a new most-popular plan clears the
    # flag on every other plan (same rule as update_plan()).
    if plan.is_popular:
        for i, other in enumerate(plans):
            if other.slug != plan.slug and other.is_popular:
                plans[i] = Plan(**{**other.model_dump(exclude=_COMPUTED_EXCLUDE), "is_popular": False})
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
        merged = plan.model_dump(exclude=_COMPUTED_EXCLUDE)
        merged.update(changes)
        updated = Plan(**merged)
        validate_yearly_totals(updated)
        validate_limit_hierarchy(updated.weekly_minutes, updated.max_video_minutes)
        plans[i] = updated
        # Most popular is exclusive: marking one plan most-popular
        # clears the flag on every other plan.
        if changes.get("is_popular") is True:
            for j, other in enumerate(plans):
                if j != i and other.is_popular:
                    plans[j] = Plan(**{**other.model_dump(exclude=_COMPUTED_EXCLUDE), "is_popular": False})
        save_plans(plans)
        return updated
    return None


def set_razorpay_plan_id(slug: str, billing: str, razorpay_plan_id: str, currency: str = "INR") -> Plan | None:
    """Store a Razorpay plan id from the "Sync to Razorpay" admin
    action. billing is "monthly" or "yearly"; currency is "INR" or
    "USD" (USD ids live in the *_usd fields). Returns the updated
    plan, or None when the slug is unknown."""
    currency = (currency or "INR").strip().upper()
    if currency == "USD":
        field = "razorpay_plan_id_monthly_usd" if billing == "monthly" else "razorpay_plan_id_yearly_usd"
    else:
        field = "razorpay_plan_id_monthly" if billing == "monthly" else "razorpay_plan_id_yearly"
    return update_plan(slug, PlanUpdate(**{field: razorpay_plan_id}))


def validate_clip_count(plan_slug: str, requested_clips: int) -> tuple[bool, str]:
    """Return (ok, message). Requested clips above the plan cap fail (422)."""
    plan = get_plan(plan_slug)
    if plan is None:
        return False, f"Unknown plan: {plan_slug}."
    if requested_clips < 1:
        return False, "Requested clips must be at least 1."
    if requested_clips > MAX_CLIPS_PER_VIDEO:
        return False, f"No video can generate more than {MAX_CLIPS_PER_VIDEO} clips."
    if requested_clips > int(plan.max_clips_per_video or MAX_CLIPS_PER_VIDEO):
        return False, (f"Your {plan.name} plan renders at most {plan.max_clips_per_video} "
                       f"clips per video — upgrade for more.")
    return True, "OK"
