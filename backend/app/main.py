"""ShortSage backend — Phase 1 + admin-configurable plans / retention / SMTP.

Auth is REAL: register/login/Google go to Supabase Auth (see
backend/app/supabase_auth.py). No login is ever faked. Plans/health/version
are real and read from backend/data/plans.json. Admin edits require the
HttpOnly session cookie set by POST /api/admin/login — there is no
X-Admin-Token header path anywhere; if no ADMIN_TOKEN is set (the
session-signing secret), admin endpoints return 501 honestly instead
of allowing silent edits.
"""
import json
import logging
import os
import threading
import uuid
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import admin_audit as admin_audit_mod
from . import admin_auth as admin_auth_mod
from . import admin_storage as admin_storage_mod
from . import admin_users as admin_users_mod
from . import alerts as alerts_mod
from . import anticheat as anticheat_mod
from . import ai_providers as ai_providers_mod
from . import billing_settings as billing_settings_mod
from . import razorpay_billing as razorpay_mod
from . import custom_ai as custom_ai_mod
from . import analysis as analysis_mod
from . import auth_methods as auth_methods_mod
from . import terms_agreement as terms_agreement_mod
from . import auth_password as auth_password_mod
from . import beta as beta_mod
from . import captions as captions_mod
from . import caption_style as caption_style_mod
from . import virality as virality_mod
from . import clip_duration as clip_duration_mod
from . import credits as credits_mod
from . import flags as flags_mod
from . import job_timings as job_timings_mod
from . import password_reset as password_reset_mod
from . import pages as pages_mod
from . import payments as payments_mod
from . import recovery_pin as recovery_pin_mod
from . import country as country_mod
from . import devices as devices_mod
from . import email as email_mod
from . import maintenance as maintenance_mod
from . import notifications as notifications_mod
from . import offers as offers_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import queue as queue_mod
from . import rate_limits as rate_limits_mod
from . import ratios as ratios_mod
from . import render as render_mod
from . import clip_clean as clip_clean_mod
from . import clips_editor as clips_editor_mod
from . import combine as combine_mod
from . import connections as connections_mod
from . import filler_words as filler_words_mod
from . import publish_jobs as publish_jobs_mod
from . import publish_settings as publish_settings_mod
from . import contact as contact_mod
from . import referrals as referrals_mod
from . import security as security_mod
from . import storage as storage_mod
from . import storage_sweep as storage_sweep_mod
from . import storage_usage as storage_usage_mod
from . import subscriptions as subscriptions_mod
from . import topups as topups_mod
from . import usage_limits as usage_limits_mod
from . import supabase_auth as supabase_auth_mod
from . import uploads as uploads_mod
from . import versions as versions_mod
from . import watermark as watermark_mod
from . import youtube_publish as youtube_publish_mod
from . import instagram_publish as instagram_publish_mod
from . import facebook_publish as facebook_publish_mod
from . import tiktok_publish as tiktok_publish_mod
from . import meta_graph as meta_graph_mod
from . import meta_oauth as meta_oauth_mod
from . import signed_urls as signed_urls_mod
from . import instagram_graph as instagram_graph_mod
from . import facebook_graph as facebook_graph_mod
from . import live_watch as live_watch_mod
from . import turnstile as turnstile_mod
from . import social_links as social_links_mod
from . import user_bans as user_bans_mod
from . import user_watermark as user_watermark_mod
from .maintenance import MaintenanceMiddleware, MaintenanceSettings, MaintenanceUpdate
from .rate_limits import RateLimitMiddleware, RateLimitsUpdate
from .ratios import RatioUpdate, VideoRatio
from .security import SecurityHeadersMiddleware
from .watermark import WatermarkPublicSettings, WatermarkSettings, WatermarkSettingsUpdate
from .captions import CaptionLanguage, CaptionLanguageCreate, CaptionLanguageUpdate
from .plans import MAX_CLIPS_PER_VIDEO, Plan, PlanCreate, PlanUpdate, create_plan, delete_plan, get_plan, load_plans, update_plan, validate_clip_count
from .schemas import (
    AdminLoginRequest,
    AdminLoginResponse,
    AiSettingsUpdate,
    AutoBanSettingsUpdate,
    BanUserRequest,
    BetaFeatureCreate,
    BetaFeatureUpdate,
    CustomProviderCreate,
    CustomProviderReorder,
    CustomProviderUpdate,
    AuthMethodsResponse,
    AuthMethodsUpdate,
    ChangePasswordRequest,
    ClipCaptionRequest,
    ClipDurationRequest,
    ClipRatioRequest,
    CombineClipsRequest,
    CombinedVideo,
    CountrySetRequest,
    CreateJobRequest,
    CreateProjectRequest,
    CreditsAdjustRequest,
    CreditsGrantRequest,
    DeviceCheckRequest,
    DeviceUnbindRequest,
    ForensicRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    FlagsUpdateRequest,
    GatewayKeysUpdate,
    GatewayPriorityUpdate,
    GoogleAuthRequest,
    HighlightClip,
    HighlightsUpdateRequest,
    LoginRequest,
    MessageResponse,
    NotificationBroadcastRequest,
    PasswordStrengthRequest,
    PaymentOrderRequest,
    PinClearRequest,
    ReferralApplyRequest,
    ReferralCodeAction,
    ReferralSettingsUpdate,
    RefreshRequest,
    RegisterRequest,
    RenderRequest,
    ReorderClipsRequest,
    RefundRequest,
    ReportProgressRequest,
    ResetPasswordRequest,
    RetentionRequest,
    SendVerificationRequest,
    SetPinRequest,
    SetUserPlanRequest,
    SmtpSettingsUpdate,
    TrimClipRequest,
    TurnstileSettingsUpdate,
    UpdateProjectRequest,
    UpgradeBonusRequest,
    ValidateClipsRequest,
    VerifyPinRequest,
    VerifyResetCodeRequest,
    YoutubeClientRequest,
    YoutubeExchangeRequest,
    YoutubePublishRequest,
    CleanClipRequest,
    FillerWordsUpdate,
    PublishSettingsUpdate,
    InstagramPublishRequest,
    FacebookPublishRequest,
    TiktokClientRequest,
    TiktokExchangeRequest,
    TiktokPublishRequest,
    MetaClientRequest,
    MetaExchangeRequest,
    MetaSelectPageRequest,
    PublishRequest,
    RescheduleRequest,
    SocialLinksUpdate,
)

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("shortsage.api")

APP_NAME = "ShortSage"
VERSION = "0.6.0-phase6"
PHASE = 6

app = FastAPI(title=f"{APP_NAME} API", version=VERSION)

# Storage sweeper daemon (storage fix 2026-11-22): deletes expired
# projects on a daily schedule. Sleeps the full interval before the
# first sweep, and is a no-op when SHORTSAGE_STORAGE_SWEEP_ENABLED=0
# (test suites run with it off).
storage_sweep_mod.ensure_started()

# Razorpay Subscriptions (razorpay_billing.py) needs no daemon: the
# gateway charges on its own schedule and the backend only reacts to
# verified webhooks. The downgrade job (users whose period ended
# with no renewal) runs from POST /api/admin/razorpay/run-downgrades
# and from the nightly sweeper — on the free Render tier a real
# scheduler (or the paid host) is needed for guaranteed runs.

# Phase 8A — Live Watch (watch-only): router + boot sweep. The sweep
# marks sessions left `watching` by a restart as `interrupted` and
# settles their credits; watches never auto-resume.
app.include_router(live_watch_mod.router)
live_watch_mod.mark_interrupted_on_boot()

# Phase 6: record this build in the version history (once per process).
versions_mod.record_build(VERSION, PHASE)

# Middleware order (last added runs FIRST, so execution order is the
# reverse of the adds below): CORS (outermost) -> SecurityHeaders
# (headers on every response, incl. 429/503) -> Maintenance (503
# short-circuit while updating) -> RateLimit -> route. CORS stays
# outermost so a browser fetch still sees its headers on an error
# response instead of a CORS error. See rate_limits.py / security.py /
# maintenance.py.
app.add_middleware(RateLimitMiddleware)
app.add_middleware(MaintenanceMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

app.add_middleware(
    CORSMiddleware,
    # Local dev serves the frontend on BOTH http://localhost:3000 and
    # http://127.0.0.1:3000 — browsers treat them as different origins,
    # so both must be allowed or the dashboard's API calls are blocked
    # by CORS (upload fails, projects fail to fetch). Production sets
    # CORS_ORIGINS explicitly to the real frontend origin(s).
    allow_origins=[o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["*"],
)


ADMIN_SESSION_COOKIE = "shortsage-admin"


def _allowed_admin_origins() -> set[str]:
    """Origins allowed to make cookie-authenticated admin requests:
    exactly CORS_ORIGINS (same env, same default as the CORS
    middleware) as scheme://netloc, lowercased. "*" allows any."""
    origins = {
        o.strip().lower()
        for o in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
        if o.strip()
    }
    if "*" in origins:
        return {"*"}
    parsed = set()
    for origin in origins:
        p = urlparse(origin)
        if p.scheme and p.netloc:
            parsed.add(f"{p.scheme}://{p.netloc}")
    return parsed


def _admin_origin_allowed(request: Request) -> bool:
    """CSRF guard for the admin session cookie (M2). The cookie is
    Secure + SameSite=None + allow_credentials, so a cross-site page
    could otherwise ride the admin's browser session. A request is
    allowed when it carries no Origin/Referer at all (a non-browser
    client such as curl or a test — CSRF needs a browser sending the
    cookie automatically) or when every Origin/Referer it carries
    matches CORS_ORIGINS. A foreign Origin/Referer is refused."""
    allowed = _allowed_admin_origins()
    if "*" in allowed:
        return True
    for header in (request.headers.get("origin"), request.headers.get("referer")):
        if not header:
            continue
        p = urlparse(header)
        if not p.scheme or not p.netloc:
            return False
        if f"{p.scheme}://{p.netloc}".lower() not in allowed:
            return False
    return True


def _enforce_admin_csrf(request: Request) -> None:
    """Refuse a state-changing admin request from a foreign origin
    (403). Safe methods (GET/HEAD/OPTIONS) never change state, so
    they are not checked."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if not _admin_origin_allowed(request):
        raise HTTPException(status_code=403, detail="Cross-origin admin request refused.")


def auth_configured() -> bool:
    return bool(
        os.getenv("SUPABASE_URL")
        and os.getenv("SUPABASE_ANON_KEY")
        and os.getenv("SUPABASE_SERVICE_KEY")
    )


def _not_configured() -> HTTPException:
    return HTTPException(status_code=501, detail="Auth not configured — set Supabase keys (SUPABASE_URL and SUPABASE_SERVICE_KEY) in the backend environment.")


def require_admin(request: Request) -> str:
    """Admin gate, cookie-only (D1): the request must carry a valid
    admin session in the HttpOnly cookie set by POST /api/admin/login.
    There is NO header path — no X-Admin-Token, no raw ADMIN_TOKEN.
    Returns the signed-in admin's email (for the audit log). No
    ADMIN_TOKEN configured -> 501 (honest, never an open admin).
    Missing/invalid/expired/revoked session -> 401. A state-changing
    request from a foreign Origin/Referer -> 403 (CSRF guard)."""
    if not os.getenv("ADMIN_TOKEN"):
        raise HTTPException(status_code=501, detail="Admin access is not configured — set ADMIN_TOKEN in the backend environment.")
    if request is None:
        raise HTTPException(status_code=401, detail="Admin sign-in required.")
    _enforce_admin_csrf(request)
    email = _admin_session_email(request)
    if not email:
        raise HTTPException(status_code=401, detail="Admin sign-in required.")
    return email


def _admin_session_email(request: Request) -> str | None:
    """Best-effort admin email from the session cookie: the signed-in
    admin's email when the cookie holds a valid, unexpired,
    not-revoked session, else None. Never raises — callers that only
    need to know 'is this an admin request' use this."""
    if request is None:
        return None
    token = request.cookies.get(ADMIN_SESSION_COOKIE)
    if not token:
        return None
    try:
        return admin_auth_mod.verify_admin_session(token)
    except Exception:  # noqa: BLE001 - an unreadable session is "not admin"
        return None


def _identity_email(
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> str:
    """Resolve the caller's email.
    - A Bearer token always wins: it is verified against Supabase and
      the email comes from Supabase, never from a client header.
    - The X-User-Email header is a LOCAL-DEV fallback ONLY when no
      Supabase keys are configured. When it is used, a warning is
      logged — it is never trusted in production.
    - With keys configured and no Bearer token: 401. The frontend must
      send the Supabase access token (returned by /api/auth/login)."""
    if authorization and authorization.startswith("Bearer "):
        if not auth_configured():
            raise HTTPException(status_code=501, detail="Auth is not configured — set Supabase keys in the backend environment.")
        try:
            user = supabase_auth_mod.get_user(authorization[len("Bearer "):].strip())
        except supabase_auth_mod.SupabaseAuthError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from e
        email = (user.get("email") or "").strip().lower()
        if not email or "@" not in email:
            raise HTTPException(status_code=401, detail="Invalid or expired session. Sign in again.")
        _enforce_not_banned(email)
        return email
    if auth_configured():
        raise HTTPException(
            status_code=401,
            detail="Sign in required — send your Supabase access token in the Authorization header.",
        )
    logger.warning("X-User-Email fallback used with no Supabase keys configured (local dev only).")
    email = (x_user_email or "").strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=401, detail="Sign in required — send your account email in the X-User-Email header.")
    _enforce_not_banned(email)
    return email


def _signed_in_email(authorization: str | None, x_user_email: str | None = None) -> str | None:
    """Best-effort signed-in user email — None when there is no token,
    it is invalid, or auth is not configured. Never raises: publish
    endpoints use it to choose between the user's own connection and
    the owner's, and fall through to the next option. With Supabase
    keys configured, only a verified Bearer token counts; without
    keys (local dev / test servers) the X-User-Email header is the
    local-dev identity, exactly like _identity_email."""
    if authorization and authorization.startswith("Bearer "):
        if not auth_configured():
            return None
        try:
            user = supabase_auth_mod.get_user(authorization[len("Bearer "):].strip())
        except Exception:  # noqa: BLE001 - invalid/expired token means "not this user"
            return None
        email = (user.get("email") or "").strip().lower()
        return email if "@" in email else None
    if not auth_configured():
        email = (x_user_email or "").strip().lower()
        return email if "@" in email else None
    return None


def _check_clip_owner(project: dict | None, user_email: str | None) -> None:
    """A signed-in user may only clean or publish clips from their
    own projects. A project with no recorded owner (old projects)
    and a pure admin call (no signed-in user) are not blocked —
    the admin's own fallback is the owner connection."""
    if not user_email or project is None:
        return
    owner = (project.get("user_email") or "").strip().lower()
    if owner and owner != user_email.strip().lower():
        raise HTTPException(status_code=403, detail="This clip belongs to another account.")


def _admin_token_valid(request: Request) -> bool:
    """True when the request carries a valid admin session cookie.
    No error is raised — callers decide what to do when the caller
    is not an admin. A cross-site request never counts as admin
    (CSRF: a foreign Origin must not ride the admin's cookie into
    the owner's-connection fallback on publish endpoints)."""
    if not _admin_origin_allowed(request):
        return False
    return _admin_session_email(request) is not None


def _enforce_not_banned(email: str | None) -> None:
    """Ban gate (Part 6): a banned email gets a 403 carrying the ban
    reason and the support contact — never a silent 401. The wording
    is fixed in user_bans.banned_message() so login, the shared auth
    path and every other check say exactly the same thing."""
    ban = user_bans_mod.get_ban(email)
    if ban is not None:
        raise HTTPException(
            status_code=403,
            detail=user_bans_mod.banned_message(str(ban.get("reason") or "")),
        )


def _enforce_anticheat(email: str | None = None, device_id: str | None = None,
                       ip: str | None = None) -> None:
    """Anti-cheat gate: a temporarily auto-blocked email/device/ip gets
    a plain 403. Never leaks scores or rule names to the caller."""
    keys = [
        k for k in (
            anticheat_mod.email_key(email),
            anticheat_mod.device_key(device_id),
            anticheat_mod.ip_key(ip),
        )
        if k
    ]
    if keys and anticheat_mod.check_blocked(keys):
        raise HTTPException(status_code=403, detail=anticheat_mod.BLOCKED_MESSAGE)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "app": APP_NAME, "version": VERSION, "auth_configured": auth_configured(), "smtp_configured": email_mod.smtp_configured()}


@app.get("/api/version")
def version() -> dict:
    return {
        "app": APP_NAME,
        "version": VERSION,
        "phase": PHASE,
        "builds_recorded": len([e for e in versions_mod.list_entries(200) if e.get("kind") == "build"]),
        "settings_snapshots": len([e for e in versions_mod.list_entries(200) if e.get("kind") == "snapshot"]),
    }


# --- Phase 6 helpers: server-owned plan, credits, flags ------------------
# The user's plan comes from their subscription (subscriptions.py) —
# never from a client-sent plan_slug. These helpers are the single
# place that resolves it, so no endpoint can accidentally trust the
# frontend again.

def _effective_plan(email: str):
    """The plan that governs this user (server-side subscription)."""
    return subscriptions_mod.effective_plan(email)


def _project_quality(project: dict, user_email: str, ratio_id: str | None = None) -> dict:
    """Honest output-quality block for a project (user order 2026-11-23):
    detected source resolution + what the render REALLY produces on the
    user's plan (min(source, plan cap) — never upscaled) + what their
    balance covers at that quality. Never raises and never invents a
    source: an unknown source reports source_label None and the label
    never claims True 4K. Keys: source_width/height/label,
    output_width/height/label, quality_multiplier, is_true_4k,
    plan_slug, minutes_remaining, effective_minutes (balance minutes
    divided by the multiplier — how many minutes of video at this
    quality the balance covers) and effective_minutes_text."""
    plan_slug = _effective_plan(user_email).slug
    ratio = ratios_mod.get_ratio(ratio_id) if ratio_id else None
    if ratio is None:
        saved = ratios_mod.ratio_for_clip(project.get("id") or "")
        ratio = ratios_mod.get_ratio(saved.get("ratio") or "9:16") or ratios_mod.get_default_ratio()
    dims = render_mod.source_dimensions(project)
    if dims is None:
        q = render_mod.output_quality(0, 0, plan_slug, ratio)
    else:
        q = render_mod.output_quality(dims[0], dims[1], plan_slug, ratio)
    try:
        bal = credits_mod.get_balance(user_email)
        remaining = float(bal.get("minutes_remaining") or 0)
    except Exception:  # noqa: BLE001 — quality must never break a read
        remaining = 0.0
    mult = float(q["quality_multiplier"])
    effective = round(remaining / mult, 2) if mult > 0 else round(remaining, 2)
    q["minutes_remaining"] = round(remaining, 2)
    q["effective_minutes"] = effective
    if q["source_label"]:
        q["effective_minutes_text"] = (
            f"Your {remaining:g} minutes = {effective:g} min of video at {q['output_label']}"
        )
    else:
        q["effective_minutes_text"] = (
            f"Your {remaining:g} minutes at {q['output_label']} (source quality not detected yet)"
        )
    q["plan_slug"] = plan_slug
    return q


def _validate_requested_plan(plan_slug: str | None) -> None:
    """A client-sent plan slug must at least be a real plan (unknown
    slug -> 422, same as before Phase 6). The slug is validated only
    — it never decides any cap, price or limit."""
    if plan_slug is None:
        return
    try:
        security_mod.validate_code(plan_slug, "plan slug")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if get_plan(plan_slug) is None:
        raise HTTPException(status_code=422, detail=f"Unknown plan: {plan_slug}.")


def _enforce_credits(email: str, minutes_needed: float, clips_needed: int) -> None:
    """422 with a plain message when the user cannot afford the work.
    WEEKLY-ONLY: the monthly credits check is disabled — the weekly
    limit in usage_limits.py is the only minute gate, so this is a
    no-op."""
    if credits_mod.weekly_only_limits():
        return
    ok, message = credits_mod.check_available(email, minutes_needed, clips_needed)
    if not ok:
        raise HTTPException(status_code=422, detail=message)


def _enforce_flag(name: str) -> None:
    """503 with a plain message when an admin kill switch is off."""
    try:
        flags_mod.require(name)
    except ValueError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


# --- Plans (public reads the same store admins edit) -----------------------

def _public_plan_dict(plan: Plan) -> dict:
    """A plan as the PUBLIC API shows it: the stored plan minus the
    hidden clip cap and every safety limit (2026-11-23 — those
    values are admin-only and must never appear in a public
    response, including GET /api/plans and GET /api/plans/{slug}),
    and minus the retired weekly-only columns (daily_minutes and
    the monthly/clips columns — kept in storage but unused and
    never shown). Returned as a plain dict (no response_model) so
    FastAPI cannot re-add the stripped fields from model defaults."""
    data = plan.model_dump(mode="json")
    for field in usage_limits_mod.HIDDEN_FIELDS:
        data.pop(field, None)
    for field in usage_limits_mod.DEPRECATED_PUBLIC_FIELDS:
        data.pop(field, None)
    return data


def _reserve_credits_or_none(email: str, minutes: float, clips: int,
                             reason: str, ref: str | None,
                             multiplier: float = 1.0) -> dict | None:
    """Weekly-only: the monthly credits reserve is disabled, so
    this returns None (no hold is made — the minutes were already
    charged once, at analyze, against the weekly limit). Legacy
    (flag off): the real credits reserve. Callers must pass
    reservation["id"] if reservation else None."""
    if credits_mod.weekly_only_limits():
        return None
    return credits_mod.reserve(email, minutes, clips, reason=reason, ref=ref,
                               multiplier=multiplier)


@app.get("/api/plans")
def list_plans(
    request: Request,
    country: str | None = None,
    cf_ipcountry: str | None = Header(default=None, alias="CF-IPCountry"),
    x_country: str | None = Header(default=None, alias="X-Country"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> list[dict]:
    # A "contact" plan has no list price: public_view() nulls its
    # prices out so the pricing pages never advertise one. The admin
    # endpoints return the stored plan with its anchor prices.
    # STRICT CURRENCY RULE: the public endpoint returns ONLY the
    # caller's currency — the other currency's price fields are
    # nulled out, so the browser literally cannot render the wrong
    # currency (Indian visitors see only INR, foreign only USD).
    # Currency resolution: locked country (signed-in) > the visitor's
    # explicit region choice (?country=) > IP geolocation > INR.
    email = _signed_in_email(authorization, x_user_email)
    client_ip = request.client.host if request.client else None
    resolved = country_mod.resolve_currency(email=email, country_param=country,
                                            cf_ipcountry=cf_ipcountry, x_country=x_country,
                                            client_ip=client_ip)
    currency = resolved["currency"]
    out: list[dict] = []
    for p in load_plans():
        view = p.public_view()
        if currency == "INR":
            view = view.model_copy(update={
                "price_monthly_usd_cents": None, "price_yearly_total_usd_cents": None})
        else:
            view = view.model_copy(update={
                "price_monthly_inr_paise": None, "price_yearly_total_inr_paise": None})
        out.append(_public_plan_dict(view))
    return out


@app.get("/api/plans/{slug}")
def get_plan_by_slug(
    slug: str,
    request: Request,
    country: str | None = None,
    cf_ipcountry: str | None = Header(default=None, alias="CF-IPCountry"),
    x_country: str | None = Header(default=None, alias="X-Country"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    # Identifier allowlist (security.py): a slug with quotes/SQL in it
    # is invalid input (422), never a lookup — it can never reach a query.
    try:
        security_mod.validate_code(slug, "plan slug")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    plan = get_plan(slug)
    if plan is None:
        raise HTTPException(status_code=404, detail=f"Unknown plan: {slug}.")
    # Same strict-currency nulling as the list endpoint (see above).
    email = _signed_in_email(authorization, x_user_email)
    client_ip = request.client.host if request.client else None
    resolved = country_mod.resolve_currency(email=email, country_param=country,
                                            cf_ipcountry=cf_ipcountry, x_country=x_country,
                                            client_ip=client_ip)
    view = plan.public_view()
    if resolved["currency"] == "INR":
        view = view.model_copy(update={
            "price_monthly_usd_cents": None, "price_yearly_total_usd_cents": None})
    else:
        view = view.model_copy(update={
            "price_monthly_inr_paise": None, "price_yearly_total_inr_paise": None})
    return _public_plan_dict(view)


# --- Billing display settings (GST line) -----------------------------------

@app.get("/api/billing/settings")
def billing_settings() -> dict:
    """Public billing display settings: the GST line the pricing
    pages and the order summary show ("GST included" / "GST extra").
    No secrets, no prices — safe to call without signing in."""
    settings = billing_settings_mod.get_billing_settings()
    return {"gst_mode": settings["gst_mode"], "gst_text": billing_settings_mod.get_gst_text()}


class BillingSettingsUpdate(BaseModel):
    gst_mode: str | None = None


@app.patch("/api/admin/billing/settings")
def admin_update_billing_settings(body: BillingSettingsUpdate, request: Request) -> dict:
    """Admin: set the GST display mode ("included" or "extra").
    Audit-logged; an invalid value is a 422."""
    admin_email = require_admin(request)
    try:
        settings = billing_settings_mod.set_billing_settings({"gst_mode": body.gst_mode})
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "billing_settings_updated", f"GST display set to '{settings['gst_mode']}'.", admin_email)
    return {"gst_mode": settings["gst_mode"], "gst_text": billing_settings_mod.get_gst_text()}


# --- Virality score weights (admin config) ---------------------------------
# The combined virality_score is calculated on the server from the
# three sub-scores with these weights (default 40/30/30). The public
# GET is safe (weights are not secret); only an admin can change them.

class ViralityWeightsUpdate(BaseModel):
    hook: float | None = None
    context: float | None = None
    engagement: float | None = None


@app.get("/api/virality/weights")
def virality_weights() -> dict:
    """Current virality weights (hook / context / engagement)."""
    return {"weights": virality_mod.get_weights()}


@app.get("/api/admin/virality/weights")
def admin_virality_weights(request: Request) -> dict:
    require_admin(request)
    return {"weights": virality_mod.get_weights()}


@app.patch("/api/admin/virality/weights")
def admin_update_virality_weights(body: ViralityWeightsUpdate, request: Request) -> dict:
    """Admin: set the virality weights. They must be 0-100 each and
    add up to 100 — anything else is a 422. Audit-logged."""
    admin_email = require_admin(request)
    current = virality_mod.get_weights()
    merged = {**current, **{k: v for k, v in body.model_dump().items() if v is not None}}
    try:
        weights = virality_mod.set_weights(merged)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "virality_weights_updated",
        f"Virality weights set to hook={weights['hook']:g} context={weights['context']:g} engagement={weights['engagement']:g}.",
        admin_email)
    return {"weights": weights}


# --- Caption style (admin defaults) ----------------------------------------
# The animated word-highlight caption defaults. The public GET is
# safe (style is not secret); only an admin can change the defaults.
# A clip can override the style for one re-render (restyle endpoint).

class CaptionStyleUpdate(BaseModel):
    max_words_per_line: int | None = None
    font_size: int | None = None
    text_color: str | None = None
    highlight_color: str | None = None
    outline: int | None = None
    shadow: int | None = None
    background_box: bool | None = None
    position: str | None = None
    animation: str | None = None


@app.get("/api/caption-style")
def caption_style() -> dict:
    """Current caption style defaults + whether word-highlight
    captions are enabled (server flag)."""
    return {**caption_style_mod.get_caption_style(),
            "word_captions_enabled": flags_mod.is_enabled("word_captions"),
            "virality_enabled": flags_mod.is_enabled("virality")}


@app.get("/api/admin/caption-style")
def admin_caption_style(request: Request) -> dict:
    require_admin(request)
    return caption_style_mod.get_caption_style()


@app.patch("/api/admin/caption-style")
def admin_update_caption_style(body: CaptionStyleUpdate, request: Request) -> dict:
    """Admin: set the caption style defaults. Invalid values are a
    422. Audit-logged."""
    admin_email = require_admin(request)
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        style = caption_style_mod.set_caption_style(updates)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "caption_style_updated",
        f"Caption style defaults updated ({', '.join(f'{k}={v}' for k, v in updates.items())}).",
        admin_email)
    return style


# --- Cost test (benchmark + timing report) ----------------------------------
# The processing worker records the measured duration of every stage
# of every job (see job_timings.py). This page is the admin's view of
# it: average server seconds per video minute (overall and by
# transcription model), CPU/RAM during jobs, monthly capacity from
# the server size, and the resulting cost per processing minute
# against each plan's price per minute. Only an admin can read or
# change it; the settings change is audit-logged.

class CostTestSettingsUpdate(BaseModel):
    monthly_server_cost: float | None = None
    monthly_ai_cost: float | None = None
    cost_currency: str | None = None
    server_cores: int | None = None
    usable_percent: float | None = None


@app.get("/api/admin/cost-test")
def admin_cost_test(request: Request) -> dict:
    """Admin: the benchmark summary — averages, capacity, cost per
    processing minute and the per-plan comparison, plus recent jobs."""
    require_admin(request)
    return job_timings_mod.cost_summary()


@app.patch("/api/admin/cost-test/settings")
def admin_update_cost_test_settings(body: CostTestSettingsUpdate, request: Request) -> dict:
    """Admin: set the cost-test inputs (monthly server cost, monthly
    AI cost, currency, server cores, usable percent). Invalid values
    are a 422. Audit-logged."""
    admin_email = require_admin(request)
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        settings = job_timings_mod.set_settings(updates)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "cost_test_settings_updated",
        f"Cost test settings updated ({', '.join(f'{k}={v}' for k, v in updates.items())}).",
        admin_email)
    return {"settings": settings}


@app.get("/api/admin/cost-test/jobs")
def admin_cost_test_jobs(request: Request, limit: int = 50) -> dict:
    """Admin: job timing records, newest first."""
    require_admin(request)
    return {"jobs": job_timings_mod.list_timings(limit=limit)}


@app.get("/api/admin/job-timings/{job_id}")
def admin_job_timing(job_id: str, request: Request) -> dict:
    """Admin: one job's timing record (every stage, totals, CPU/RAM)."""
    require_admin(request)
    record = job_timings_mod.get_timing(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail="No timing record for this job.")
    return record


@app.get("/api/admin/plans", response_model=list[Plan])
def admin_list_plans(request: Request) -> list[Plan]:
    require_admin(request)
    return load_plans()


@app.patch("/api/admin/plans/{slug}", response_model=Plan)
def admin_update_plan(slug: str, body: PlanUpdate, request: Request) -> Plan:
    admin_email = require_admin(request)
    try:
        security_mod.validate_code(slug, "plan slug")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Phase 6: snapshot the current settings BEFORE the change, so
    # rollback can restore the previous known-good state.
    versions_mod.snapshot(f"Before plan change: {slug}")
    try:
        updated = update_plan(slug, body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Unknown plan: {slug}.")
    logger.info("Admin updated plan %s", slug)
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("plan_updated", f"Plan {slug} updated ({changed}).", admin_email)
    return updated


@app.post("/api/admin/plans", response_model=Plan, status_code=201)
def admin_create_plan(body: PlanCreate, request: Request) -> Plan:
    """Create a plan. Duplicate slug -> 409, malformed slug -> 422
    (identifier allowlist), missing/negative fields -> 422 (pydantic).
    Writes an audit row; the new plan shows in GET /api/admin/plans
    and on the public pricing page immediately."""
    admin_email = require_admin(request)
    try:
        security_mod.validate_code(body.slug, "plan slug")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if get_plan(body.slug) is not None:
        raise HTTPException(status_code=409, detail=f"A plan with slug '{body.slug}' already exists.")
    # Phase 6: snapshot the current settings BEFORE the change, so
    # rollback can restore the previous known-good state.
    versions_mod.snapshot(f"Before plan create: {body.slug}")
    try:
        created = create_plan(body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if created is None:  # lost a race with another create of the same slug
        raise HTTPException(status_code=409, detail=f"A plan with slug '{body.slug}' already exists.")
    logger.info("Admin created plan %s", body.slug)
    admin_audit_mod.log_admin_event("plan_created", f"Plan {body.slug} ({body.name}) created.", admin_email)
    return created


@app.delete("/api/admin/plans/{slug}", response_model=Plan)
def admin_delete_plan(slug: str, request: Request) -> Plan:
    """Delete a plan — only when nobody is subscribed to it. With
    subscribers the delete is REFUSED (409) naming the subscriber
    count and pointing the admin at POST /api/admin/users/{email}/plan
    to move them first. Unknown slug -> 404. Writes an audit row."""
    admin_email = require_admin(request)
    try:
        security_mod.validate_code(slug, "plan slug")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    plan = get_plan(slug)
    if plan is None:
        raise HTTPException(status_code=404, detail=f"Unknown plan: {slug}.")
    subscriber_count = sum(
        1 for r in subscriptions_mod.list_subscriptions() if r.get("plan_slug") == slug
    )
    if subscriber_count > 0:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot delete the {plan.name} plan: {subscriber_count} subscriber(s) "
                f"are still on it. Move them first with "
                f"POST /api/admin/users/{{email}}/plan, then delete the plan."
            ),
        )
    versions_mod.snapshot(f"Before plan delete: {slug}")
    deleted = delete_plan(slug)
    if deleted is None:  # lost a race with another delete of the same slug
        raise HTTPException(status_code=404, detail=f"Unknown plan: {slug}.")
    logger.info("Admin deleted plan %s", slug)
    admin_audit_mod.log_admin_event("plan_deleted", f"Plan {slug} ({plan.name}) deleted.", admin_email)
    return deleted


# --- Contact form (Business / "contact" plans) ---------------------------

@app.post("/api/contact", response_model=contact_mod.ContactSubmission, status_code=201)
def submit_contact(body: contact_mod.ContactCreate) -> contact_mod.ContactSubmission:
    """Public contact form. Server-validated (pydantic + email shape)
    and rate-limited ("contact" rule: 5/hour per IP). The submission
    is saved and the success message returned even when the admin
    notification email fails — email is best-effort only (SMTP is
    out of scope); the admin also gets an in-app notification."""
    ok, detail = contact_mod.validate_create(body)
    if not ok:
        raise HTTPException(status_code=422, detail=detail)
    sub = contact_mod.create_submission(body)
    contact_mod.notify_admin_of_submission(sub)
    return sub


@app.get("/api/admin/contact", response_model=list[contact_mod.ContactSubmission])
def admin_list_contact(request: Request) -> list[contact_mod.ContactSubmission]:
    require_admin(request)
    return contact_mod.list_submissions()


@app.patch("/api/admin/contact/{submission_id}", response_model=contact_mod.ContactSubmission)
def admin_mark_contact_replied(submission_id: str, request: Request) -> contact_mod.ContactSubmission:
    """Mark a contact submission as replied. Unknown id -> 404."""
    admin_email = require_admin(request)
    sub = contact_mod.mark_replied(submission_id)
    if sub is None:
        raise HTTPException(status_code=404, detail=f"Unknown contact submission: {submission_id}.")
    admin_audit_mod.log_admin_event("contact_replied", f"Contact submission {submission_id} marked as replied.", admin_email)
    return sub


# --- Offers (server-side, admin-configurable) ------------------------------
# The launch offer (buy one year, get the first month free) is defined
# here in the server store and applied at order creation
# (payments.py) — the client never sends an amount or an offer id.

@app.get("/api/offers")
def list_active_offers() -> list[dict]:
    """Public: the offers live right now. The pricing page shows the
    "First month free" badge only while an offer is active."""
    return [offers_mod.public_offer(o) for o in offers_mod.active_offers()]


@app.get("/api/admin/offers", response_model=list[offers_mod.Offer])
def admin_list_offers(request: Request) -> list[offers_mod.Offer]:
    """Admin: every offer, active or not, with its enable flag and
    end date."""
    require_admin(request)
    return offers_mod.list_offers()


@app.post("/api/admin/offers", response_model=offers_mod.Offer, status_code=201)
def admin_create_offer(body: offers_mod.OfferCreate, request: Request) -> offers_mod.Offer:
    """Admin: create an offer. A duplicate id -> 422."""
    admin_email = require_admin(request)
    try:
        offer = offers_mod.create_offer(body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("offer_created", f"Offer {offer['id']} created.", admin_email)
    return offer


@app.patch("/api/admin/offers/{offer_id}", response_model=offers_mod.Offer)
def admin_update_offer(offer_id: str, body: offers_mod.OfferUpdate, request: Request) -> offers_mod.Offer:
    """Admin: change an offer — name, description, enabled, end
    date, and the discount itself (months_free / percent). Unknown
    id -> 404; a bad discount value -> 422 (nothing is stored)."""
    admin_email = require_admin(request)
    try:
        offer = offers_mod.update_offer(offer_id, body)
    except ValueError as e:
        if str(e).startswith("Unknown offer"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("offer_updated", f"Offer {offer_id} updated ({changed}).", admin_email)
    return offer


# --- Watermark: burned-in at render, text + logo separately toggled ---

@app.get("/api/watermark/settings", response_model=WatermarkPublicSettings)
def watermark_settings(plan_slug: str | None = None) -> WatermarkPublicSettings:
    """Public: what the renderer needs for a plan. ``watermark_on`` is
    False for Studio Pro / Enterprise — no filters are applied at all."""
    return watermark_mod.public_settings(plan_slug)


@app.get("/api/admin/watermark", response_model=WatermarkSettings)
def admin_get_watermark(request: Request) -> WatermarkSettings:
    require_admin(request)
    return watermark_mod.load_settings()


@app.patch("/api/admin/watermark", response_model=WatermarkSettings)
def admin_update_watermark(
    body: WatermarkSettingsUpdate, request: Request
) -> WatermarkSettings:
    admin_email = require_admin(request)
    result = watermark_mod.update_settings(body)
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("watermark_updated", f"Watermark settings updated ({changed}).", admin_email)
    return result


@app.post("/api/admin/clips/{clip_id}/forensic")
def admin_create_forensic(
    clip_id: str, body: ForensicRequest, request: Request
) -> dict:
    """Generate + store the invisible forensic code for a clip.
    The code is only a code until the Phase 4 worker embeds its bits
    into the video (luma LSB) — ``embedded`` stays False until then."""
    admin_email = require_admin(request)
    result = watermark_mod.record_forensic_code(clip_id, body.user_id)
    admin_audit_mod.log_admin_event("forensic_code_created", f"Forensic code created for clip {clip_id} (user {body.user_id}).", admin_email)
    return result


@app.get("/api/admin/clips/{clip_id}/forensic")
def admin_get_forensic(
    clip_id: str, request: Request
) -> dict:
    require_admin(request)
    record = watermark_mod.get_forensic_code(clip_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"No forensic code stored for clip: {clip_id}.")
    return record


# --- Your watermark: a paid user uploads THEIR OWN logo, and it REPLACES
# the ShortSage mark on their clips (one mark only, same moving-logo
# treatment). Free users keep the ShortSage watermark forced ON and
# cannot upload or enable a custom logo. Every gate is server-side:
# the plan is read from the live subscription, never from the client.

@app.get("/api/me/watermark")
def my_watermark(user_email: str = Depends(_identity_email)) -> dict:
    """Current custom-watermark status for the signed-in user."""
    return user_watermark_mod.get_status(user_email)


@app.get("/api/me/watermark/logo")
def my_watermark_logo(user_email: str = Depends(_identity_email)):
    """The user's stored logo (transparent PNG), for the settings-page
    preview. Only the owner can fetch it."""
    path = user_watermark_mod.logo_path(user_email)
    if path is None:
        raise HTTPException(status_code=404, detail="No watermark logo uploaded yet.")
    return FileResponse(path, media_type="image/png")


@app.post("/api/me/watermark/logo")
async def upload_my_watermark_logo(
    file: UploadFile = File(...),
    user_email: str = Depends(_identity_email),
) -> dict:
    """Upload (or replace) the user's own watermark logo. Paid plans
    only — Free gets 403 with an upgrade hint. PNG/JPG only, max
    2 MB, auto-converted to a transparent PNG; a file whose
    background cannot be removed is rejected (422), never stored."""
    status = user_watermark_mod.get_status(user_email)
    if not status["can_upload"]:
        raise HTTPException(
            status_code=403,
            detail="Custom watermarks are available on paid plans. Upgrade to add your own watermark.",
        )
    if (file.content_type or "").lower() not in user_watermark_mod.ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=422, detail="Upload a PNG or JPG image.")
    data = await file.read()
    if len(data) > user_watermark_mod.MAX_LOGO_BYTES:
        raise HTTPException(status_code=422, detail="Logo is too big — max 2 MB.")
    if len(data) == 0:
        raise HTTPException(status_code=422, detail="Uploaded file is empty.")
    try:
        png_bytes = user_watermark_mod.convert_upload_to_png(data)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return user_watermark_mod.save_logo(user_email, png_bytes)


@app.delete("/api/me/watermark/logo")
def delete_my_watermark_logo(user_email: str = Depends(_identity_email)) -> dict:
    """Remove the user's watermark logo (and disable it)."""
    return user_watermark_mod.delete_logo(user_email)


@app.patch("/api/me/watermark")
def set_my_watermark(
    body: user_watermark_mod.UserWatermarkUpdate,
    user_email: str = Depends(_identity_email),
) -> dict:
    """Enable/disable the user's own watermark. Enabling is a paid
    plan feature and needs an uploaded logo first."""
    status = user_watermark_mod.get_status(user_email)
    if body.enabled and not status["can_upload"]:
        raise HTTPException(
            status_code=403,
            detail="Custom watermarks are available on paid plans. Upgrade to add your own watermark.",
        )
    try:
        return user_watermark_mod.set_enabled(user_email, body.enabled)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


# --- Clip-count validation (max 20 per video, plan-dependent) --------------

@app.post("/api/clips/validate")
def validate_clips(body: ValidateClipsRequest, user_email: str = Depends(_identity_email)) -> dict:
    # Phase 6: the cap comes from the user's server-owned plan, not
    # the plan_slug in the body (validated only — an unknown slug is
    # still a 422, and an SQL-injection slug never reaches a lookup).
    _validate_requested_plan(body.plan_slug)
    ok, message = validate_clip_count(_effective_plan(user_email).slug, body.requested_clips)
    if not ok:
        raise HTTPException(status_code=422, detail=message)
    return {"ok": True, "detail": message, "max_clips_per_video": MAX_CLIPS_PER_VIDEO}


# --- Video ratios: 9:16 default, user picks, plan-gated ---------------------

@app.get("/api/ratios", response_model=list[VideoRatio])
def list_ratios() -> list[VideoRatio]:
    """Public: only admin-enabled ratios. 9:16 (Shorts / Reels) is the
    default — a clip with no ratio chosen renders 9:16."""
    return ratios_mod.load_enabled_ratios()


@app.get("/api/admin/ratios", response_model=list[VideoRatio])
def admin_list_ratios(request: Request) -> list[VideoRatio]:
    require_admin(request)
    return ratios_mod.load_ratios()


@app.patch("/api/admin/ratios/{ratio_id}", response_model=VideoRatio)
def admin_update_ratio(
    ratio_id: str, body: RatioUpdate, request: Request
) -> VideoRatio:
    admin_email = require_admin(request)
    try:
        updated = ratios_mod.update_ratio(ratio_id, body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Unknown video ratio: {ratio_id}.")
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("ratio_updated", f"Video ratio {ratio_id} updated ({changed}).", admin_email)
    return updated


@app.post("/api/clips/{clip_id}/ratio")
def set_clip_ratio(clip_id: str, body: ClipRatioRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Pick a ratio for a clip. Unknown / disabled / plan-locked ratios
    are a 422 naming the plan needed — the server is the real gate, the
    frontend lock icons are only a hint. The plan comes from the
    user's subscription, never from the body (Phase 6)."""
    _validate_requested_plan(body.plan_slug)
    try:
        return ratios_mod.set_clip_ratio(clip_id, body.ratio, _effective_plan(user_email).slug)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/clips/{clip_id}/ratio")
def get_clip_ratio(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The clip's chosen ratio — or the default 9:16 when none is chosen."""
    return ratios_mod.ratio_for_clip(clip_id)


# --- Live progress: real stages, honest percent, SSE + polling --------------

@app.post("/api/jobs", status_code=201)
def create_job(
    body: CreateJobRequest, user_email: str = Depends(_identity_email)
) -> dict:
    """Create a processing job. This endpoint creates a DEMO job
    (``demo: true``) — its stages move only via POST /advance, so the
    UI can be tested end-to-end. Real jobs are created by the Phase 2
    worker (demo=False) and move only via POST /report, when the
    worker actually finishes work. The percent never moves on a timer."""
    return progress_mod.create_job(
        body.video_name,
        user_email=user_email,
        project_id=body.project_id,
        duration_sec=body.duration_sec,
        size_mb=body.size_mb,
        total_clips=body.total_clips,
        demo=True,
    )


@app.get("/api/jobs/{job_id}/progress")
def job_progress(job_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Polling fallback: current stage / percent / message / ETA."""
    job = progress_mod.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}.")
    return job


@app.get("/api/jobs/{job_id}/stream")
async def job_stream(job_id: str) -> StreamingResponse:
    """Live SSE stream: pushes a `progress` event whenever the stage
    or percent actually changes (plus a heartbeat). Ends after the
    final event when the job is done / failed / cancelled.

    Deliberately NOT gated on sign-in: EventSource cannot send an
    Authorization header, and a job id is a 128-bit random capability
    — the stream reveals only that one job's progress, never any user
    data. The polling fallback (GET /progress) IS gated."""
    if progress_mod.get_job(job_id) is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}.")
    return StreamingResponse(
        progress_mod.progress_stream(job_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/jobs/{job_id}/advance")
def job_advance(job_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Dev-only: move a DEMO job one stage forward. Real jobs return
    403 here — only the worker's /report moves them."""
    try:
        job = progress_mod.advance(job_id)
    except ValueError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}.")
    return job


@app.post("/api/jobs/{job_id}/report")
def job_report(job_id: str, body: ReportProgressRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Worker reporting hook (Phase 2/3): the worker calls this when a
    stage (part-)finishes. This is the ONLY way a real job's percent
    moves. A report for an earlier stage is ignored — progress never
    goes backwards. ``error`` fails the job and freezes the percent."""
    try:
        job = progress_mod.report_progress(
            job_id,
            body.stage,
            stage_fraction=body.stage_fraction,
            message=body.message,
            current_clip=body.current_clip,
            total_clips=body.total_clips,
            error=body.error,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}.")
    return job


@app.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str, user_email: str = Depends(_identity_email)) -> dict:
    job = progress_mod.cancel_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}.")
    return job


# --- Captions: multi-language (admin adds languages) ------------------------

@app.get("/api/captions/languages", response_model=list[CaptionLanguage])
def list_caption_languages() -> list[CaptionLanguage]:
    """Public: only enabled caption languages (for the selector)."""
    return captions_mod.load_enabled_languages()


@app.get("/api/admin/captions/languages", response_model=list[CaptionLanguage])
def admin_list_caption_languages(request: Request) -> list[CaptionLanguage]:
    require_admin(request)
    return captions_mod.load_languages()


@app.post("/api/admin/captions/languages", response_model=CaptionLanguage, status_code=201)
def admin_add_caption_language(
    body: CaptionLanguageCreate, request: Request
) -> CaptionLanguage:
    admin_email = require_admin(request)
    try:
        added = captions_mod.add_language(body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("caption_language_added", f"Caption language {body.code} ({body.name}) added.", admin_email)
    return added


@app.patch("/api/admin/captions/languages/{code}", response_model=CaptionLanguage)
def admin_update_caption_language(
    code: str, body: CaptionLanguageUpdate, request: Request
) -> CaptionLanguage:
    admin_email = require_admin(request)
    try:
        updated = captions_mod.update_language(code, body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Unknown caption language: {code}.")
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("caption_language_updated", f"Caption language {code} updated ({changed}).", admin_email)
    return updated


@app.delete("/api/admin/captions/languages/{code}")
def admin_delete_caption_language(
    code: str, request: Request
) -> dict:
    admin_email = require_admin(request)
    error = captions_mod.delete_language(code)
    if error:
        # Core/default/unknown all fail as 422 except unknown -> 404.
        if error.startswith("Unknown"):
            raise HTTPException(status_code=404, detail=error)
        raise HTTPException(status_code=422, detail=error)
    admin_audit_mod.log_admin_event("caption_language_deleted", f"Caption language {captions_mod.normalise_code(code)} deleted.", admin_email)
    return {"detail": f"Caption language {captions_mod.normalise_code(code)} deleted."}


@app.post("/api/clips/{clip_id}/captions", status_code=201)
def add_clip_caption(clip_id: str, body: ClipCaptionRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Save a caption track for a clip. The language must be enabled —
    a disabled or unknown language is a 422, so it can never be rendered."""
    try:
        track = captions_mod.save_caption_track(clip_id, body.language, body.text)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return track


@app.get("/api/clips/{clip_id}/captions")
def list_clip_captions(clip_id: str, user_email: str = Depends(_identity_email)) -> list[dict]:
    return captions_mod.list_caption_tracks(clip_id)


# --- Country lock: set once at signup, user can never change it --------

@app.get("/api/geo/country")
def geo_country(
    request: Request,
    cf_ipcountry: str | None = Header(default=None, alias="CF-IPCountry"),
    x_country: str | None = Header(default=None, alias="X-Country"),
) -> dict:
    """Visitor country. Precedence: Cloudflare CF-IPCountry header >
    X-Country header > server-side IP geolocation (cached 24h) >
    unknown (the UI falls back to INR + a "Change region" link).
    Used to pre-fill the signup form and to pick the display
    currency for signed-out visitors."""
    client_ip = request.client.host if request.client else None
    return country_mod.detect_country(cf_ipcountry, x_country, client_ip)


@app.get("/api/user/country")
def user_country(
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    email = _identity_email(x_user_email, authorization)
    record = country_mod.get_country(email)
    if record is None:
        return {"email": email, "country": None, "currency": None, "locked": False, "set_at": None, "source": None}
    return {"email": email, "locked": True, **record}


@app.post("/api/user/country", status_code=201)
def set_user_country(
    body: CountrySetRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Set the country ONCE (at signup). A second call is a 403 — the
    country is locked after signup. An invalid country code is a 422,
    not a 403 (a 403 must mean "locked", never "bad input")."""
    email = _identity_email(x_user_email, authorization)
    if not country_mod.valid_country(body.country):
        raise HTTPException(status_code=422, detail="Invalid country. Use a 2-letter country code, e.g. IN, US, GB.")
    try:
        record = country_mod.set_country_once(email, body.country, source="signup")
    except ValueError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    return {"email": email, "locked": True, **record}


@app.patch("/api/user/country")
def patch_user_country(
    _body: CountrySetRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Users can never change their country — always 403, locked or not.
    Only an admin can change it (POST /api/admin/users/{id}/country)."""
    _identity_email(x_user_email, authorization)
    raise HTTPException(status_code=403, detail=country_mod.LOCKED_MESSAGE)


@app.post("/api/admin/users/{user_id}/country")
def admin_set_user_country(
    user_id: str, body: CountrySetRequest, request: Request
) -> dict:
    """Admin override — the only way to change a saved country.
    Audit-logged (see country_audit.log / audit_logs)."""
    require_admin(request)
    try:
        record = country_mod.admin_set_country(user_id, body.country)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"user_id": user_id.strip().lower(), "locked": True, **record, "audit": country_mod.audit_tail(5)}


# --- Projects: retention (nullable = Permanent) + delete anytime -----------

@app.post("/api/projects", status_code=201)
def create_project(body: CreateProjectRequest, user_email: str = Depends(_identity_email)) -> dict:
    # Phase 6: the plan recorded on the project comes from the
    # user's subscription, never from the body's plan_slug (which is
    # validated only — an unknown slug is still a 422).
    _validate_requested_plan(body.plan_slug)
    retention = body.retention_days if body.retention_set else "default"
    try:
        return projects_mod.create_project(str(uuid.uuid4()), body.name, _effective_plan(user_email).slug, retention)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}")
def get_project(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # Honest quality notice (2026-11-23): detected source resolution +
    # real output quality on this user's plan + what their balance
    # covers at it. A copy, so the stored record never gains a stale
    # quality block.
    out = dict(project)
    out["quality"] = _project_quality(project, user_email)
    return out


@app.patch("/api/projects/{project_id}/retention")
def update_retention(project_id: str, body: RetentionRequest, user_email: str = Depends(_identity_email)) -> dict:
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    try:
        updated = projects_mod.set_retention(project_id, body.retention_days)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return updated  # type: ignore[return-value]


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # Delete the stored source video AND every generated file too
    # (clips, combined outputs, analysis) — "delete anytime" means
    # the project is gone entirely, not just the row. Missing files
    # are skipped, never an error.
    try:
        storage_usage_mod.delete_project_files(project_id, project)
    except Exception:  # noqa: BLE001 — the record is still deleted; log and move on
        logger.exception("Could not delete stored files for project %s", project_id)
    projects_mod.delete_project(project_id)
    return {"detail": "Project deleted, including its source video and generated clips. This cannot be undone."}


@app.get("/api/projects")
def list_projects(user_email: str = Depends(_identity_email)) -> list[dict]:
    """All projects, newest first (demo project included until real
    uploads replace it)."""
    return projects_mod.list_projects()


@app.patch("/api/projects/{project_id}")
def rename_project(project_id: str, body: UpdateProjectRequest, user_email: str = Depends(_identity_email)) -> dict:
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    try:
        updated = projects_mod.update_project(project_id, body.name)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return updated  # type: ignore[return-value]


@app.get("/api/projects/{project_id}/download")
def download_project_source(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Download the project's original source video. Local storage
    serves the file; R2 redirects to a signed URL (private bucket)."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    key = project.get("storage_key")
    if not key:
        raise HTTPException(status_code=404, detail="This project has no stored video yet.")
    storage = storage_mod.get_storage()
    if isinstance(storage, storage_mod.R2Storage):
        return RedirectResponse(url=storage.download_url(key), status_code=302)
    path = storage.path_for(key)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Stored video file not found on this server.")
    return FileResponse(
        path,
        media_type=project.get("mime") or "video/mp4",
        filename=project.get("original_filename") or f"{project_id}.mp4",
    )


# --- Phase 3: analysis (transcript + AI highlights) ------------------------

@app.post("/api/projects/{project_id}/analyze", status_code=202)
def analyze_project(project_id: str, request: Request, x_user_email: str | None = Header(default=None, alias="X-User-Email"), authorization: str | None = Header(default=None)) -> dict:
    """Start transcription + highlight analysis for a validated
    project. 202 means "queued", NOT "analysed" — poll the returned
    job (GET /api/jobs/{id}/progress) for the real result. The
    transcript is produced locally and free; AI highlights need the
    admin-configured provider key, and the analysis says so honestly
    when it is missing."""
    user_email = _identity_email(x_user_email, authorization)
    _enforce_anticheat(email=user_email, ip=rate_limits_mod.client_ip(request))
    _enforce_flag("analysis")
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # Phase 6: analysis itself is free, but it is pointless (and
    # wasteful) when the user has no minutes or clips left to render
    # anything with — 422 with a plain message. Weekly-only: the
    # monthly credits check is a no-op; the weekly check below is
    # the gate.
    _enforce_credits(user_email, minutes_needed=0.01, clips_needed=1)
    # Weekly usage limit (2026-11-23): video-too-long, storage and
    # the weekly minute check, then reserve the video minutes under
    # one lock. A re-analysis of a video that already has a
    # transcript charges nothing (no new transcription), and a job
    # already running for this project is reused without a second
    # reserve.
    usage_reservation = None
    try:
        usage_reservation = usage_limits_mod.check_and_reserve_for_analyze(user_email, project)
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        result = analysis_mod.trigger_analysis(
            project_id, user_email=user_email,
            reserve_id=usage_reservation["reserve_id"] if usage_reservation else None)
    except ValueError as e:
        if usage_reservation is not None:
            usage_limits_mod.release_reserve(usage_reservation["reserve_id"])
        raise HTTPException(status_code=422, detail=str(e)) from e
    if usage_reservation is not None and result.get("reused"):
        # A job started between the reserve and the trigger — the
        # reused job already carries its own reserve, so this one
        # was never needed; release it instead of orphaning it.
        usage_limits_mod.release_reserve(usage_reservation["reserve_id"])
    return result


@app.get("/api/projects/{project_id}/analysis")
def get_analysis(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The saved analysis for a project: transcript segments (with
    word timestamps), detected language, AI highlight suggestions,
    the user's selected clips, and the AI provider status. 404 when
    no analysis exists yet — analyse the project first."""
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    analysis = analysis_mod.load_analysis(project_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="This project has not been analysed yet.")
    # Honest quality notice (2026-11-23): same block as the project
    # response, so the analysis page can show it without a second call.
    out = dict(analysis)
    out["quality"] = _project_quality(projects_mod.get_project(project_id), user_email)
    return out


@app.patch("/api/projects/{project_id}/highlights")
def update_highlights(project_id: str, body: HighlightsUpdateRequest, user_email: str = Depends(_identity_email)) -> dict:
    """The user picks / edits the final clips from the suggestions
    (or writes their own ranges). Every clip is re-validated against
    the real video length and the plan cap — the server never trusts
    client timestamps. Returns the saved selection."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    analysis = analysis_mod.load_analysis(project_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="This project has not been analysed yet.")
    plan = _effective_plan(user_email)
    # Weekly-only: the plan's per-video clip cap is retired — the
    # only clip cap is the hidden fair-use project cap (admin-only
    # value, enforced again at render by check_render_safety).
    max_clips = usage_limits_mod.effective_limits(
        user_email, plan).get("hidden_max_clips_per_project") or 20
    duration = float(project.get("duration_sec") or 0)
    # The project's chosen max clip length (default 60s) — over-long
    # clips are clamped to it here, keeping the title, and marked
    # clamped so the UI can say the clip was shortened.
    max_clip_sec = clip_duration_mod.effective_max_clip_sec(project, analysis)
    selected = ai_providers_mod.validate_highlights(
        [c.model_dump() for c in body.selected], duration, max_clips, max_clip_sec
    )
    if body.selected and not selected:
        raise HTTPException(
            status_code=422,
            detail="None of those clips are usable — every clip must be inside the video (at least 3 seconds long).",
        )
    analysis["selected"] = selected
    analysis_mod.save_analysis(project_id, analysis)
    return {"project_id": project_id, "selected": selected, "max_clips": max_clips}


@app.patch("/api/projects/{project_id}/clip-duration")
def set_clip_duration(project_id: str, body: ClipDurationRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Set this project's max clip length: one of 15, 30, 60, 90,
    120, 180 seconds (default 60). Stored server-side on the
    project; the next analysis picks highlights at the new max, and
    the next render enforces it. Anything else is a 422 — the
    server decides, never the client alone."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    try:
        max_clip_sec = clip_duration_mod.validate_max_clip_sec(body.max_clip_sec)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    projects_mod.attach_source(project_id, max_clip_sec=max_clip_sec)
    return {"project_id": project_id, "max_clip_sec": max_clip_sec}


# --- Phase 4: render (vertical MP4s + subtitles) ---------------------------

@app.post("/api/projects/{project_id}/render", status_code=202)
def render_project(
    request: Request,
    project_id: str,
    body: RenderRequest | None = None,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Render the project's SAVED clip selection into real vertical
    MP4s. 202 means "queued", NOT "rendered" — poll the returned job
    for the real result. Ratio defaults to the saved choice (9:16);
    captions default to the analysis language. Plan gates apply:
    locked ratios, non-English captions on Starter, and the per-video
    clip cap are all 422s here, never silent downgrades. Weekly-only:
    minutes are charged once, at analyze, against the weekly limit —
    a render (or re-render) charges no additional minutes. The
    response still reports the estimated clip minutes and the quality
    multiplier as information, not as a charge. Quality multiplier on
    minutes (2026-11-23): 720p/1080p = 1x, 2K = 1.5x, 4K = 2x — from
    the ACTUAL output quality (min(source, plan cap), never upscaled),
    not the plan alone. Clips are never multiplied. The response
    reports the MULTIPLIED estimate (estimated_minutes +
    quality_multiplier + quality block with the real output dims,
    label, and effective minutes)."""
    user_email = _identity_email(x_user_email, authorization)
    _enforce_anticheat(email=user_email, ip=rate_limits_mod.client_ip(request))
    _enforce_flag("rendering")
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # A signed-in user renders only their own projects (same rule as
    # the publish endpoints). A pure admin call carries no identity
    # and is not blocked.
    _check_clip_owner(project, user_email)
    # Phase 6: the plan comes from the user's subscription, never
    # from the project's stored plan_slug (which only records the
    # plan at upload time).
    plan_slug = _effective_plan(user_email).slug
    analysis = analysis_mod.load_analysis(project_id)
    selected = (analysis or {}).get("selected") or []
    if body and body.clip_titles:
        wanted = set(body.clip_titles)
        selected = [c for c in selected if (c.get("title") or "") in wanted]
    # Fair-use safety limits (2026-11-23): project clip cap, daily
    # clip cap, per-clip re-render cap, render-seconds budget, and
    # the concurrent-jobs queue. A caption-only / crop-only change
    # never re-runs transcription and never charges transcription
    # minutes (renders never transcribe; analyze skips the reserve
    # when a transcript already exists). A queued job is still
    # accepted (202) with its queue position — only a full queue is
    # a 429. Every hard block is logged to safety_events.json.
    safety = {"queued": False, "queue_position": None}
    try:
        safety = usage_limits_mod.check_render_safety(
            user_email, project_id, selected,
            caption_only=bool(body.caption_only) if body else False,
            crop_only=bool(body.crop_only) if body else False)
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    # Quality multiplier on ACTUAL output minutes (2026-11-23): the
    # output is min(source, plan cap) — never upscaled — so the
    # multiplier follows the REAL output quality, not the plan: a
    # 1080p source on Enterprise costs 1x, a true 4K source costs 2x.
    # Clips are never multiplied. The saved ratio choice is resolved
    # first because the output dims (and label) depend on it.
    saved_ratio = None
    if body is None or not body.ratio_id:
        saved = ratios_mod.ratio_for_clip(project_id)
        saved_ratio = None if saved.get("is_default") else saved.get("ratio")
    ratio_id = (body.ratio_id if body else None) or saved_ratio
    _q = _project_quality(project, user_email, ratio_id=ratio_id)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(sum(max(0.0, float(c.get("end") or 0) - float(c.get("start") or 0)) for c in selected) / 60 * quality_mult, 2)
    reservation = None
    if selected:
        try:
            # Weekly-only: no monthly credits reserve — the minutes
            # were already charged once, at analyze, against the
            # weekly limit. A re-render charges nothing.
            reservation = _reserve_credits_or_none(user_email, est_minutes, len(selected), reason="render", ref=project_id, multiplier=quality_mult)
        except ValueError as e:
            # No job will be created, so drop the pending-render
            # claim the safety check recorded (it expires on its
            # own after 120s, but do not leave it counting).
            usage_limits_mod.drop_claim(safety.get("claim_id"))
            raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = render_mod.trigger_render(
            project_id,
            user_email=user_email,
            plan_slug=plan_slug,
            ratio_id=ratio_id,
            caption_code=body.caption_code if body else None,
            clip_titles=body.clip_titles if body else None,
            reservation_id=reservation["id"] if reservation else None,
        )
        # Honest estimate: the MULTIPLIED minutes this render will cost,
        # the real output quality, and what the balance covers at it.
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        if safety.get("queued"):
            result["queued"] = True
            result["queue_position"] = safety.get("queue_position")
            result["detail"] = safety.get(
                "message", "Another job is running. Yours will start when it finishes.")
        return result
    except ValueError as e:
        if reservation is not None:
            credits_mod.release(reservation["id"])
        usage_limits_mod.drop_claim(safety.get("claim_id"))
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}/clips")
def list_project_clips(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The project's rendered clips (FFprobe-validated MP4s), with
    download links. Empty until a render finishes."""
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    clips = render_mod.list_clips(project_id)
    return {"project_id": project_id, "clips": clips}


@app.get("/api/clips/{clip_id}/download")
def download_clip(clip_id: str, user_email: str = Depends(_identity_email)):
    """Download one rendered clip (real MP4 on disk). 404 when the
    clip does not exist or its file is gone."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"{clip.get('title') or clip_id}.mp4",
    )


@app.get("/api/clips/{clip_id}/srt")
def download_clip_srt(clip_id: str, user_email: str = Depends(_identity_email)):
    """Download the clip's SRT subtitles (same timings as the burned-in
    captions, clip-relative)."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.srt"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Subtitle file not found for this clip.")
    return FileResponse(
        path,
        media_type="text/plain",
        filename=f"{clip.get('title') or clip_id}.srt",
    )


@app.get("/api/media/signed/{token}")
def serve_signed_media(token: str, exp: int = 0, sig: str = "") -> FileResponse:
    """Serve one clip file behind a short-lived signed URL (Phase 3:
    Instagram's Graph API fetches the Reel video from a URL Meta can
    reach). The signature IS the auth — no session, no user id. An
    expired, revoked or forged token answers 404, exactly like a
    missing file. The token is revoked when its publish job finishes,
    so the URL dies right after the publish."""
    path = signed_urls_mod.verify(token, exp, sig)
    if not path:
        raise HTTPException(status_code=404, detail="File not found.")
    file_path = Path(path)
    # The token may only point inside the clips directory — never
    # anywhere else on disk.
    try:
        file_path.resolve().relative_to(render_mod.CLIPS_DIR.resolve())
    except (ValueError, OSError):
        raise HTTPException(status_code=404, detail="File not found.") from None
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found.")
    return FileResponse(str(file_path), media_type="video/mp4",
                        filename=file_path.name)


# --- Opus-style publishing: YouTube --------------------------------------
# The OAuth client + refresh token are the channel owner's (the admin's).
# No real upload happens without a stored refresh token — the endpoint
# returns 501 instead of faking a publish.

@app.post("/api/admin/publish/youtube/client")
def admin_set_youtube_client(
    body: YoutubeClientRequest,
    request: Request,
) -> dict:
    """Store the Google OAuth client (desktop type) for YouTube
    publishing. The secret is write-only — no GET ever returns it."""
    admin_email = require_admin(request)
    try:
        result = youtube_publish_mod.set_client(body.client_id, body.client_secret)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Values never logged — only that the client was (re)saved.
    admin_audit_mod.log_admin_event("youtube_client_saved", "YouTube OAuth client saved (client_id + client_secret replaced, stored 0600).", admin_email)
    return result


@app.get("/api/publish/youtube/auth-url")
def youtube_auth_url(
    request: Request,
) -> dict:
    """Google consent URL (youtube.upload scope). The admin opens it,
    signs in with the channel's Google account, and copies the code
    from the redirect address bar."""
    require_admin(request)
    try:
        return {"auth_url": youtube_publish_mod.build_auth_url()}
    except ValueError as e:
        raise HTTPException(status_code=501, detail=str(e)) from e


@app.post("/api/publish/youtube/exchange")
def youtube_exchange(
    body: YoutubeExchangeRequest,
    request: Request,
) -> dict:
    """Exchange the pasted auth code for tokens. The refresh token is
    stored 0600 — the app can upload from then on without another
    sign-in."""
    admin_email = require_admin(request)
    try:
        result = youtube_publish_mod.exchange_code(body.code)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("youtube_connected", f"YouTube account connected (channel: {result.get('channel_title') or 'unknown'}; refresh token stored 0600).", admin_email)
    return result


@app.get("/api/publish/youtube/status")
def youtube_status() -> dict:
    """Whether YouTube publishing is connected, and to which channel."""
    tokens = youtube_publish_mod.get_oauth()
    return {
        "connected": youtube_publish_mod.is_connected(),
        "channel_title": str(tokens.get("channel_title") or ""),
        "client_configured": bool(youtube_publish_mod.get_client().get("client_id")),
    }


@app.get("/api/publish/youtube/status")
def youtube_status() -> dict:
    """Whether YouTube publishing is connected, and to which channel."""
    tokens = youtube_publish_mod.get_oauth()
    return {
        "connected": youtube_publish_mod.is_connected(),
        "channel_title": str(tokens.get("channel_title") or ""),
        "client_configured": bool(youtube_publish_mod.get_client().get("client_id")),
    }


# --- Meta app (Instagram + Facebook, Phase 3) -----------------------------
# The admin saves the Meta developer app credentials once; each user
# then connects their OWN Instagram account (via a linked Page) and
# Facebook Page through Facebook Login. The secret is write-only.

@app.post("/api/admin/publish/meta/client")
def admin_set_meta_client(body: MetaClientRequest, request: Request) -> dict:
    """Store the Meta app ID + secret (admin only). Write-only — no
    GET ever returns the secret."""
    admin_email = require_admin(request)
    try:
        result = meta_oauth_mod.set_client(body.app_id, body.app_secret)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("meta_client_saved", "Meta app credentials saved (app ID + secret replaced, stored 0600).", admin_email)
    return result


@app.get("/api/admin/publish/meta/status")
def admin_meta_status(request: Request) -> dict:
    """Whether the Meta app is configured (admin only)."""
    require_admin(request)
    return meta_oauth_mod.public_status()


@app.get("/api/connections/meta/auth-url")
def my_meta_auth_url(provider: str = "instagram",
                     user_email: str = Depends(_identity_email)) -> dict:
    """Facebook Login consent URL for THIS user (provider instagram or
    facebook — both use Facebook Login; Instagram resolves its
    professional account from the Page the user picks). The settings
    page opens it and Meta redirects back with ?code=...&state=..."""
    provider = (provider or "instagram").strip().lower()
    if provider not in ("instagram", "facebook"):
        raise HTTPException(status_code=422, detail="provider must be 'instagram' or 'facebook'.")
    client = meta_oauth_mod.get_client()
    if not client.get("configured"):
        raise HTTPException(status_code=501, detail="Instagram and Facebook connections are not set up yet — the admin needs to add the Meta app ID + secret first.")
    scopes = meta_graph_mod.FB_LOGIN_SCOPES
    # The redirect URI needs the request to build it; use the app URL.
    # It must match EXACTLY the URI registered in the Meta app
    # (Valid OAuth Redirect URIs) — the settings page reads the
    # ?code=...&state=... Meta sends back and finishes the exchange.
    base = (os.environ.get("APP_URL") or os.environ.get("NEXT_PUBLIC_APP_URL") or "http://localhost:3000").rstrip("/")
    redirect_uri = f"{base}/dashboard/settings"
    state = meta_oauth_mod.issue_state(user_email)
    return {
        "auth_url": meta_graph_mod.build_auth_url(
            client["app_id"], redirect_uri, scopes, state),
        "redirect_uri": redirect_uri,
        "state": state,
        "provider": provider,
    }


@app.post("/api/connections/meta/exchange")
def my_meta_exchange(body: MetaExchangeRequest,
                     user_email: str = Depends(_identity_email)) -> dict:
    """Exchange the Meta auth code for a long-lived user token, then
    list the Pages this user manages. The user picks a Page next
    (POST /api/connections/meta/select-page). Page tokens never
    leave the server — the response carries only id, name and
    whether the Page has a linked Instagram account."""
    provider = (body.provider or "instagram").strip().lower()
    if provider not in ("instagram", "facebook"):
        raise HTTPException(status_code=422, detail="provider must be 'instagram' or 'facebook'.")
    client = meta_oauth_mod.get_client()
    if not client.get("configured"):
        raise HTTPException(status_code=501, detail="Instagram and Facebook connections are not set up yet — the admin needs to add the Meta app ID + secret first.")
    if not meta_oauth_mod.consume_state(user_email, body.state):
        raise HTTPException(status_code=422, detail="That Meta sign-in has expired or was already used — start the connect flow again from Settings.")
    redirect_uri = (body.redirect_uri or "").strip()
    if not redirect_uri:
        base = (os.environ.get("APP_URL") or os.environ.get("NEXT_PUBLIC_APP_URL") or "http://localhost:3000").rstrip("/")
        redirect_uri = f"{base}/dashboard/settings"
    exchanged = meta_graph_mod.exchange_code(
        client["app_id"], client["app_secret"], redirect_uri, body.code)
    if not exchanged.get("ok"):
        raise HTTPException(status_code=422, detail=str(exchanged.get("error") or "Meta would not exchange the login code."))
    long_lived = meta_graph_mod.exchange_long_lived_token(
        client["app_id"], client["app_secret"], str(exchanged["access_token"]))
    if not long_lived.get("ok"):
        raise HTTPException(status_code=422, detail=str(long_lived.get("error") or "Meta would not give a long-lived token."))
    import time as _time

    user_token = str(long_lived["access_token"])
    expires_at = int(_time.time()) + int(long_lived.get("expires_in") or 0)
    pages_result = meta_graph_mod.list_pages(user_token)
    if not pages_result.get("ok"):
        raise HTTPException(status_code=502, detail=str(pages_result.get("error") or "Meta would not list your Pages."))
    # Save the user token now (no Page picked yet); the page tokens
    # stay server-side — select-page resolves them from this token.
    if provider == "instagram":
        connections_mod.save_instagram(user_email, {"access_token": user_token,
                                                    "expires_at": expires_at,
                                                    "scope": ",".join(meta_graph_mod.FB_LOGIN_SCOPES)},
                                       account_id="", account_name="")
    else:
        connections_mod.save_facebook(user_email, {"access_token": user_token,
                                                   "expires_at": expires_at,
                                                   "scope": ",".join(meta_graph_mod.FB_LOGIN_SCOPES)},
                                      page_id="", page_name="")
    pages = []
    for page in pages_result["pages"]:
        ig = meta_graph_mod.get_instagram_account(str(page["id"]), str(page["access_token"]))
        pages.append({"id": str(page["id"]), "name": str(page.get("name") or ""),
                      "has_instagram": bool(ig.get("ok") and ig.get("instagram_user_id"))})
    return {"provider": provider, "pages": pages,
            "message": "Pick the Page to publish from." if pages else
                       "No Facebook Pages found — create a Page in Facebook first, then connect again."}


@app.post("/api/connections/meta/select-page")
def my_meta_select_page(body: MetaSelectPageRequest,
                        user_email: str = Depends(_identity_email)) -> dict:
    """Pick the Page to publish from (after the Meta code exchange).
    The Page token is resolved server-side and stored encrypted; for
    Instagram the linked professional account is resolved from the
    Page (a Page with no linked Instagram account is a 422 with
    plain words)."""
    page_id = (body.page_id or "").strip()
    if not page_id:
        raise HTTPException(status_code=422, detail="Pick a Page first.")
    # Which provider is being connected? The one with a pending user
    # token and no Page yet; Instagram wins when both are pending.
    ig_record = connections_mod.get_instagram_tokens(user_email)
    fb_record = connections_mod.get_facebook_tokens(user_email)
    provider = None
    if ig_record and not (ig_record.get("page_id") or ""):
        provider = "instagram"
    elif fb_record and not (fb_record.get("page_id") or ""):
        provider = "facebook"
    if provider is None:
        raise HTTPException(status_code=422, detail="Connect with Meta first (exchange the login code), then pick a Page.")
    record = ig_record if provider == "instagram" else fb_record
    user_token = str(record.get("access_token") or "")
    pages_result = meta_graph_mod.list_pages(user_token)
    if not pages_result.get("ok"):
        raise HTTPException(status_code=502, detail=str(pages_result.get("error") or "Meta would not list your Pages."))
    page = next((p for p in pages_result["pages"] if str(p["id"]) == page_id), None)
    if page is None:
        raise HTTPException(status_code=422, detail="That Page is not one you manage.")
    page_token = str(page.get("access_token") or "")
    page_name = str(page.get("name") or "")
    if provider == "instagram":
        ig = meta_graph_mod.get_instagram_account(page_id, page_token)
        if not ig.get("ok"):
            raise HTTPException(status_code=502, detail=str(ig.get("error") or "Meta would not read that Page."))
        ig_user_id = str(ig.get("instagram_user_id") or "")
        if not ig_user_id:
            raise HTTPException(status_code=422, detail="That Page has no Instagram account linked — link your Instagram professional account to the Page in Meta Accounts Center first (Instagram app → Settings → Accounts Centre → Pages).")
        profile = meta_graph_mod.get_instagram_profile(ig_user_id, user_token)
        account_name = str(profile.get("username") or "") if profile.get("ok") else ""
        if profile.get("ok") and (profile.get("account_type") or "").upper() not in ("BUSINESS", "CREATOR"):
            raise HTTPException(status_code=422, detail="That Instagram account is personal — switch it to a Business or Creator account in the Instagram app first (Settings → Account type → Switch to professional account).")
        connections_mod.save_instagram(user_email, {"access_token": user_token,
                                                    "expires_at": int(record.get("expires_at") or 0),
                                                    "scope": str(record.get("scope") or "")},
                                       account_id=ig_user_id,
                                       account_name=account_name or ig_user_id,
                                       page_id=page_id)
        return {"connected": True, "provider": "instagram",
                "account_name": account_name or ig_user_id, "page_name": page_name}
    connections_mod.save_facebook(user_email, {"access_token": user_token,
                                               "page_token": page_token,
                                               "expires_at": int(record.get("expires_at") or 0),
                                               "scope": str(record.get("scope") or "")},
                                  page_id=page_id, page_name=page_name)
    return {"connected": True, "provider": "facebook", "page_name": page_name}


@app.get("/api/connections/{provider}/pages")
def my_meta_pages(provider: str, user_email: str = Depends(_identity_email)) -> dict:
    """The Pages this user manages (for the picker + setup help).
    Page tokens never leave the server."""
    provider = (provider or "").strip().lower()
    if provider not in ("instagram", "facebook"):
        raise HTTPException(status_code=422, detail="provider must be 'instagram' or 'facebook'.")
    record = (connections_mod.get_instagram_tokens(user_email) if provider == "instagram"
              else connections_mod.get_facebook_tokens(user_email))
    if not record:
        raise HTTPException(status_code=501, detail=f"{provider.title()} is not connected yet — connect it in Settings first.")
    pages_result = meta_graph_mod.list_pages(str(record.get("access_token") or ""))
    if not pages_result.get("ok"):
        raise HTTPException(status_code=502, detail=str(pages_result.get("error") or "Meta would not list your Pages."))
    pages = []
    for page in pages_result["pages"]:
        ig = meta_graph_mod.get_instagram_account(str(page["id"]), str(page["access_token"]))
        pages.append({"id": str(page["id"]), "name": str(page.get("name") or ""),
                      "has_instagram": bool(ig.get("ok") and ig.get("instagram_user_id"))})
    return {"provider": provider, "pages": pages}


@app.get("/api/publish/tiktok/creator-info")
def my_tiktok_creator_info(user_email: str = Depends(_identity_email)) -> dict:
    """The creator's TikTok posting settings (audit UX): nickname,
    the privacy levels this creator may pick, max video length.
    The publish dialog shows these before the user presses Post."""
    _enforce_flag("publishing")
    _enforce_flag("tiktok_autopost")
    try:
        info = tiktok_publish_mod.get_creator_info_for_user(user_email)
    except ValueError as e:
        message = str(e)
        status = 501 if ("not connected" in message or "not set up" in message) else 422
        raise HTTPException(status_code=status, detail=message) from e
    return {"creator_info": info,
            "audit_status": publish_settings_mod.get("tiktok_audit_status") or "pending"}


# --- Per-user connected accounts: each user connects their OWN accounts ---
# YouTube works today (per-user OAuth). Instagram / Facebook / TikTok
# list honestly as "needs_setup" until their platform apps exist; the
# owner's accounts keep publishing through the admin path meanwhile.

@app.get("/api/connections")
def list_my_connections(user_email: str = Depends(_identity_email)) -> dict:
    """This user's connected accounts — YouTube, Instagram, Facebook,
    TikTok — with status and account name. Tokens are never returned."""
    return {"connections": connections_mod.list_connections(user_email)}


@app.get("/api/connections/youtube/auth-url")
def my_youtube_auth_url(user_email: str = Depends(_identity_email)) -> dict:
    """Google consent URL for THIS user's YouTube account (youtube.upload
    scope). The user opens it, signs in with their channel's Google
    account, and pastes the code to POST /api/connections/youtube/exchange."""
    try:
        return {"auth_url": youtube_publish_mod.build_auth_url()}
    except ValueError as e:
        raise HTTPException(status_code=501, detail=str(e)) from e


@app.post("/api/connections/youtube/exchange")
def my_youtube_exchange(body: YoutubeExchangeRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Exchange the pasted YouTube auth code for tokens stored under
    THIS user's account only. The refresh token is never returned."""
    try:
        result = youtube_publish_mod.exchange_code_for_user(user_email, body.code)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"connected": True, "channel_title": result.get("channel_title") or ""}


@app.delete("/api/connections/{provider}")
def disconnect_my_account(provider: str, user_email: str = Depends(_identity_email)) -> dict:
    """Disconnect one of my accounts — its stored tokens are deleted
    immediately, and ShortSage can no longer upload to it. For
    YouTube the refresh token is also revoked at Google first (best
    effort: a Google outage never blocks the local delete)."""
    if provider == "youtube":
        tokens = connections_mod.get_youtube_tokens(user_email)
        if tokens and tokens.get("refresh_token"):
            youtube_publish_mod.revoke_token(str(tokens.get("refresh_token") or ""))
    try:
        removed = connections_mod.disconnect(user_email, provider)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not removed:
        raise HTTPException(status_code=404, detail=f"No {provider} account is connected.")
    return {"disconnected": True, "provider": provider}


@app.post("/api/clips/{clip_id}/publish/youtube", status_code=202)
def publish_clip_youtube(
    clip_id: str,
    body: YoutubePublishRequest,
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    """Queue one rendered clip for YouTube as a Short. 202 means the
    publish JOB was created — poll it (GET /api/publish/jobs/{id})
    for queued / uploading / published (with the video link) /
    failed (with a readable reason and Retry). Nothing is marked
    published unless the YouTube API confirms it. Default privacy
    is private — the app never publishes publicly without being told,
    and only when the user presses Publish for this clip.
    Fast-fails (same codes as the old synchronous endpoint, so the
    connection tests still hold): unknown clip 404, unfinished clip
    422, no connection 501 naming Settings, no OAuth client 422
    'not set up'. A signed-in user publishes only their own clips,
    only through their own connection, and only when their plan
    allows auto-post (Creator and above; Free is refused 403). The
    owner's connection is the fallback for a pure admin call (no
    signed-in user). The daily per-user cap is a 429; an exhausted
    YouTube quota still creates the job, deferred to the next quota
    reset — never a silent failure."""
    _enforce_flag("publishing")
    _enforce_flag("youtube_autopost")
    if not publish_settings_mod.get("youtube_auto_post_enabled"):
        raise HTTPException(status_code=503, detail="YouTube auto-post is turned off by the admin.")
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    if clip.get("status") != "done":
        raise HTTPException(status_code=422, detail="Only a finished clip can be published.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    project = projects_mod.get_project(project_id)
    user_email = _signed_in_email(authorization, x_user_email)
    _check_clip_owner(project, user_email)
    # Per-user first: the signed-in user's OWN YouTube connection
    # uploads to their own channel. The owner's (admin) connection is
    # the fallback for a pure admin call (no signed-in user). Neither
    # connected -> 501 that names both ways to connect.
    connection = None
    job_user = user_email
    if user_email and connections_mod.get_youtube_tokens(user_email):
        connection = "user"
    elif not user_email and _admin_token_valid(request) and youtube_publish_mod.is_connected():
        connection = "owner"
        job_user = _admin_session_email(request) or "owner"
    if connection is None:
        raise HTTPException(
            status_code=501,
            detail="YouTube is not connected yet — connect your own YouTube account in Settings, or connect the channel in the admin panel.",
        )
    # Plan gate (user branch only): Free cannot publish.
    if connection == "user":
        plan = subscriptions_mod.effective_plan(user_email)
        if not plan.auto_post_enabled:
            raise HTTPException(
                status_code=403,
                detail=f"YouTube publishing is not included in the {plan.name} plan — upgrade to Creator or Studio Pro to publish clips to YouTube.",
            )
    # The OAuth client must exist before a job is queued (a stored
    # token with no client can never upload — fail now, 422).
    client = youtube_publish_mod.get_client()
    if not client.get("client_id"):
        raise HTTPException(status_code=422, detail="YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    settings = publish_settings_mod.get_settings()
    max_per_day = int(settings.get("youtube_max_uploads_per_user_per_day") or 5)
    if publish_jobs_mod.uploads_today(job_user or "") >= max_per_day:
        raise HTTPException(
            status_code=429,
            detail=f"You have reached your daily limit of {max_per_day} YouTube uploads. Try again tomorrow.",
        )
    # Quota: an exhausted budget still queues the job, deferred to
    # the next quota reset (midnight Pacific) — never a silent fail.
    deferred_reason = None
    next_attempt_at = None
    budget = int(settings.get("youtube_daily_quota_units") or 10000)
    if publish_jobs_mod.quota_used_today("youtube") + publish_jobs_mod.UPLOAD_COST > budget:
        deferred_reason = "quota"
        next_attempt_at = publish_jobs_mod.next_quota_reset_iso()
    title = body.title or str(clip.get("title") or "ShortSage clip")
    job = publish_jobs_mod.create_job(
        job_user or "owner", project_id, clip_id, title,
        description=body.description or "", tags=body.tags or [],
        privacy=body.privacy, connection=connection,
        deferred_reason=deferred_reason, next_attempt_at=next_attempt_at,
    )
    out: dict = {
        "job": job,
        "deferred": deferred_reason is not None,
        "youtube_audit_status": settings.get("youtube_audit_status") or "pending",
    }
    if deferred_reason == "quota":
        out["message"] = (
            "YouTube's daily quota is used up — your clip is queued and will upload "
            f"after the quota resets at {next_attempt_at}."
        )
    return out


# --- Unified publishing: Instagram / Facebook / TikTok (+ YouTube) ---------
# One endpoint for every platform, now or scheduled. The per-platform
# publish endpoints above (admin/owner, synchronous) stay as the
# admin fallback; this is the per-user job-based path.

_PLATFORM_FLAGS = {"youtube": "youtube_autopost", "instagram": "instagram_autopost",
                   "facebook": "facebook_autopost", "tiktok": "tiktok_autopost"}
_PLATFORM_KILL_SWITCHES = {"youtube": "youtube_auto_post_enabled",
                           "instagram": "instagram_auto_post_enabled",
                           "facebook": "facebook_auto_post_enabled",
                           "tiktok": "tiktok_auto_post_enabled"}
_PLATFORM_BUDGET_KEYS = {"instagram": "instagram_daily_budget_posts",
                         "facebook": "facebook_daily_budget_posts",
                         "tiktok": "tiktok_daily_budget_posts"}
_PLATFORM_USER_CAP_KEYS = {"youtube": "youtube_max_uploads_per_user_per_day",
                           "instagram": "instagram_max_uploads_per_user_per_day",
                           "facebook": "facebook_max_uploads_per_user_per_day",
                           "tiktok": "tiktok_max_uploads_per_user_per_day"}
_PLATFORM_LABELS = {"youtube": "YouTube", "instagram": "Instagram",
                    "facebook": "Facebook", "tiktok": "TikTok"}
_TIKTOK_PRIVACY_OPTIONS = ("SELF_ONLY", "PUBLIC_TO_EVERYONE",
                           "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR")


def _queue_publish_job(clip_id: str, body: PublishRequest,
                       user_email: str | None, request: Request) -> dict:
    """Shared creation path for the unified publish + schedule
    endpoints: validates the clip, ownership, connection, plan,
    platform client, caps and budgets, then creates the job (queued
    now, or scheduled for later). Raises HTTPException with plain
    words on any failure."""
    from datetime import datetime as _dt, timezone as _tz

    platform = (body.platform or "youtube").strip().lower()
    if platform not in publish_jobs_mod.PLATFORMS:
        raise HTTPException(status_code=422, detail=f"Unknown platform: {platform}.")
    _enforce_flag("publishing")
    _enforce_flag(_PLATFORM_FLAGS[platform])
    settings = publish_settings_mod.get_settings()
    if not settings.get(_PLATFORM_KILL_SWITCHES[platform]):
        raise HTTPException(status_code=503, detail=f"{_PLATFORM_LABELS[platform]} auto-post is turned off by the admin.")
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    if clip.get("status") != "done":
        raise HTTPException(status_code=422, detail="Only a finished clip can be published.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    project = projects_mod.get_project(project_id)
    _check_clip_owner(project, user_email)
    # Connection: the signed-in user's OWN account. YouTube keeps the
    # admin owner fallback for a pure admin call (no signed-in user).
    connection = None
    job_user = user_email
    if platform == "youtube":
        if user_email and connections_mod.get_youtube_tokens(user_email):
            connection = "user"
        elif not user_email and _admin_token_valid(request) and youtube_publish_mod.is_connected():
            connection = "owner"
            job_user = _admin_session_email(request) or "owner"
    elif platform == "instagram":
        if user_email and connections_mod.get_instagram_tokens(user_email):
            connection = "user"
    elif platform == "facebook":
        if user_email and connections_mod.get_facebook_tokens(user_email):
            connection = "user"
    elif platform == "tiktok":
        if user_email and connections_mod.get_tiktok_tokens(user_email):
            connection = "user"
    if connection is None:
        raise HTTPException(
            status_code=501,
            detail=f"{_PLATFORM_LABELS[platform]} is not connected yet — connect your {_PLATFORM_LABELS[platform]} account in Settings first.",
        )
    # Plan gate (user branch only): Free cannot publish.
    if connection == "user":
        plan = subscriptions_mod.effective_plan(user_email)
        if not plan.auto_post_enabled:
            raise HTTPException(
                status_code=403,
                detail=f"{_PLATFORM_LABELS[platform]} publishing is not included in the {plan.name} plan — upgrade to Creator or Studio Pro to publish clips.",
            )
    # The platform client must exist before a job is queued.
    if platform == "youtube" and not youtube_publish_mod.get_client().get("client_id"):
        raise HTTPException(status_code=422, detail="YouTube publishing is not set up yet — the admin needs to add the OAuth client first.")
    if platform in ("instagram", "facebook") and not meta_oauth_mod.get_client().get("configured"):
        raise HTTPException(status_code=422, detail="Instagram and Facebook publishing is not set up yet — the admin needs to add the Meta app ID + secret first.")
    if platform == "tiktok" and not (tiktok_publish_mod.get_client().get("client_key") and tiktok_publish_mod.get_client().get("client_secret")):
        raise HTTPException(status_code=422, detail="TikTok publishing is not set up yet — the admin needs to add the TikTok client key + secret first.")
    # Per-user daily cap (429 when hit).
    max_per_day = int(settings.get(_PLATFORM_USER_CAP_KEYS[platform]) or 5)
    if publish_jobs_mod.uploads_today(job_user or "", platform) >= max_per_day:
        raise HTTPException(
            status_code=429,
            detail=f"You have reached your daily limit of {max_per_day} {_PLATFORM_LABELS[platform]} uploads. Try again tomorrow.",
        )
    # Central daily budget: YouTube counts quota units, the others
    # count posts. An exhausted budget still creates the job,
    # deferred to the next reset — never a silent failure.
    deferred_reason = None
    next_attempt_at = None
    if platform == "youtube":
        budget = int(settings.get("youtube_daily_quota_units") or 10000)
        if publish_jobs_mod.quota_used_today("youtube") + publish_jobs_mod.UPLOAD_COST > budget:
            deferred_reason = "quota"
            next_attempt_at = publish_jobs_mod.next_quota_reset_iso()
    else:
        budget = int(settings.get(_PLATFORM_BUDGET_KEYS[platform]) or 0)
        if publish_jobs_mod.posts_today(platform) >= budget:
            deferred_reason = "quota"
            next_attempt_at = publish_jobs_mod.next_utc_day_reset_iso()
    # Scheduling: the time must be in the future, the plan must allow
    # it, the user must be under their scheduled-post cap, and the
    # clip must still exist then (retention).
    scheduled_for = None
    timezone_name = "UTC"
    if (body.scheduled_for or "").strip():
        if not settings.get("scheduler_enabled"):
            raise HTTPException(status_code=503, detail="Scheduling is turned off by the admin.")
        _enforce_flag("scheduler")
        plan = subscriptions_mod.effective_plan(user_email) if user_email else None
        if plan is not None and not plan.scheduler_enabled:
            raise HTTPException(
                status_code=403,
                detail=f"Scheduling is not included in the {plan.name} plan — upgrade to Creator or Studio Pro to schedule posts.",
            )
        try:
            target = _dt.fromisoformat((body.scheduled_for or "").strip())
        except ValueError:
            raise HTTPException(status_code=422, detail="Give a valid date and time to schedule the post for.") from None
        if target.tzinfo is None:
            target = target.replace(tzinfo=_tz.utc)
        if target <= _dt.now(_tz.utc):
            raise HTTPException(status_code=422, detail="The scheduled time must be in the future.")
        cap = plan.max_scheduled_posts if plan is not None else None
        # None means unlimited (Business) — only a missing plan falls
        # back to the admin default. Treating None as "use default"
        # would cap Business at 10.
        if cap is None and plan is None:
            cap = int(settings.get("max_scheduled_posts_default") or 10)
        if cap is not None and publish_jobs_mod.scheduled_count_for_user(job_user or "") >= cap:
            raise HTTPException(
                status_code=422,
                detail=f"You already have {cap} scheduled posts — cancel or wait for one to post before scheduling another.",
            )
        expires_at = (project or {}).get("expires_at") if isinstance(project, dict) else None
        if expires_at:
            try:
                expiry = _dt.fromisoformat(str(expires_at))
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=_tz.utc)
                if target > expiry:
                    raise HTTPException(
                        status_code=422,
                        detail=f"This clip is kept only until {expiry.strftime('%Y-%m-%d %H:%M UTC')} — it would be deleted before the scheduled time. Pick an earlier time or extend the project's retention.",
                    )
            except ValueError:
                pass
        scheduled_for = target.isoformat()
        timezone_name = (body.timezone or "UTC").strip() or "UTC"
    # TikTok privacy: accept the API levels or the plain words.
    privacy = (body.privacy or "private").strip()
    if platform == "tiktok" and privacy not in _TIKTOK_PRIVACY_OPTIONS:
        privacy = {"private": "SELF_ONLY", "unlisted": "MUTUAL_FOLLOW_FRIENDS",
                   "public": "PUBLIC_TO_EVERYONE"}.get(privacy, "SELF_ONLY")
    title = body.title or str(clip.get("title") or "ShortSage clip")
    job = publish_jobs_mod.create_job(
        job_user or "owner", project_id, clip_id, title,
        description=body.description or "", tags=body.tags or [],
        privacy=privacy, connection=connection,
        deferred_reason=deferred_reason, next_attempt_at=next_attempt_at,
        platform=platform, scheduled_for=scheduled_for,
        timezone_name=timezone_name,
        idempotency_key=body.idempotency_key,
        page_id=body.page_id,
        commercial_content=bool(body.commercial_content),
        music_consent=bool(body.music_consent),
        is_aigc=bool(body.is_aigc),
    )
    out: dict = {"job": job, "deferred": deferred_reason is not None,
                 "platform": platform}
    if platform == "youtube":
        out["youtube_audit_status"] = settings.get("youtube_audit_status") or "pending"
    if platform == "instagram":
        out["instagram_review_status"] = settings.get("instagram_review_status") or "pending"
    if platform == "facebook":
        out["facebook_review_status"] = settings.get("facebook_review_status") or "pending"
    if platform == "tiktok":
        out["tiktok_audit_status"] = settings.get("tiktok_audit_status") or "pending"
    if deferred_reason == "quota":
        out["message"] = (
            f"{_PLATFORM_LABELS[platform]}'s daily limit is used up — your clip is queued and will upload "
            f"after the limit resets at {next_attempt_at}."
        )
    if scheduled_for:
        out["message"] = f"Scheduled for {scheduled_for}."
    return out


@app.post("/api/clips/{clip_id}/publish", status_code=202)
def publish_clip_unified(
    clip_id: str,
    body: PublishRequest,
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    """Publish one rendered clip to any platform, now or scheduled
    (scheduled_for + timezone). 202 means the publish JOB was created
    — poll it for queued / uploading / processing / published (with
    the link) / failed (readable reason + Retry). Nothing is marked
    published unless the platform confirms it. A signed-in user
    publishes only their own clips, only through their own
    connection, and only when their plan allows it (Free is refused
    403). The same idempotency key twice returns the first job —
    a double-tap can never post twice."""
    user_email = _signed_in_email(authorization, x_user_email)
    return _queue_publish_job(clip_id, body, user_email, request)


@app.post("/api/clips/{clip_id}/schedule", status_code=202)
def schedule_clip(
    clip_id: str,
    body: PublishRequest,
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    """Schedule one rendered clip for a later post. scheduled_for is
    required here (use /publish for posting now). The time is in the
    timezone the user picked; the job runs when its time comes."""
    if not (body.scheduled_for or "").strip():
        raise HTTPException(status_code=422, detail="Give a date and time to schedule the post for.")
    user_email = _signed_in_email(authorization, x_user_email)
    return _queue_publish_job(clip_id, body, user_email, request)


@app.get("/api/schedule")
def list_my_schedule(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    """My scheduled posts (soonest first) plus my recent publish jobs.
    A pure admin call lists every scheduled job."""
    user_email = _signed_in_email(authorization, x_user_email)
    if user_email:
        scheduled = publish_jobs_mod.list_scheduled_for_user(user_email)
        recent = publish_jobs_mod.list_jobs_for_user(user_email, limit=20)
        plan = subscriptions_mod.effective_plan(user_email)
        return {"scheduled": scheduled, "recent": recent,
                "scheduler_enabled": bool(plan.scheduler_enabled),
                "max_scheduled_posts": plan.max_scheduled_posts,
                "scheduled_count": len(scheduled)}
    if _admin_token_valid(request):
        jobs = publish_jobs_mod.list_all_jobs(limit=200)
        scheduled = [j for j in jobs if j.get("status") == "scheduled"]
        scheduled.sort(key=lambda j: j.get("scheduled_for") or "")
        return {"scheduled": scheduled, "recent": jobs[:20],
                "scheduler_enabled": True, "max_scheduled_posts": None,
                "scheduled_count": len(scheduled)}
    raise HTTPException(status_code=401, detail="Sign in required.")


@app.get("/api/schedule/week")
def schedule_week(
    start: str | None = None,
    timezone: str | None = "UTC",
    request: Request = None,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    """Week view: 7 days from `start` (a date, default today in the
    user's timezone), each day with its scheduled jobs. Times are
    stored in UTC; the frontend shows them in the user's timezone."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from zoneinfo import ZoneInfo as _ZoneInfo

    user_email = _signed_in_email(authorization, x_user_email)
    if not user_email and not _admin_token_valid(request):
        raise HTTPException(status_code=401, detail="Sign in required.")
    tz_name = (timezone or "UTC").strip() or "UTC"
    try:
        tz = _ZoneInfo(tz_name)
    except Exception:
        tz = _tz.utc
        tz_name = "UTC"
    if start:
        try:
            day0 = _dt.fromisoformat(start).date()
        except ValueError:
            raise HTTPException(status_code=422, detail="Give a valid start date (YYYY-MM-DD).") from None
    else:
        day0 = _dt.now(tz).date()
    days = []
    for offset in range(7):
        day = day0 + _td(days=offset)
        days.append({"date": day.isoformat(), "jobs": []})
    if user_email:
        scheduled = publish_jobs_mod.list_scheduled_for_user(user_email, limit=200)
    else:
        scheduled = [j for j in publish_jobs_mod.list_all_jobs(limit=200)
                     if j.get("status") == "scheduled"]
    for job in scheduled:
        when = publish_jobs_mod._parse_when(job.get("scheduled_for"))
        if when is None:
            continue
        local_day = when.astimezone(tz).date().isoformat()
        for day in days:
            if day["date"] == local_day:
                day["jobs"].append(job)
                break
    return {"timezone": tz_name, "start": day0.isoformat(), "days": days}


@app.post("/api/publish/jobs/{job_id}/cancel")
def cancel_publish_job(
    job_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Cancel a scheduled or queued publish job (owner only). A job
    already uploading cannot be cancelled."""
    job = publish_jobs_mod.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Publish job not found: {job_id}.")
    user_email = _identity_email(x_user_email, authorization)
    if job.get("user_id") != user_email:
        raise HTTPException(status_code=403, detail="This publish job belongs to another account.")
    try:
        return {"job": publish_jobs_mod.cancel_job(job_id, user_email)}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/publish/jobs/{job_id}/reschedule")
def reschedule_publish_job(
    job_id: str,
    body: RescheduleRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Move a scheduled job to a new time (owner only)."""
    job = publish_jobs_mod.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Publish job not found: {job_id}.")
    user_email = _identity_email(x_user_email, authorization)
    if job.get("user_id") != user_email:
        raise HTTPException(status_code=403, detail="This publish job belongs to another account.")
    try:
        return {"job": publish_jobs_mod.reschedule_job(job_id, user_email,
                                                       body.scheduled_for, body.timezone)}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


# --- Publish jobs (YouTube auto-post) ---------------------------------------


@app.get("/api/publish/jobs/{job_id}")
def get_publish_job(
    job_id: str,
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    """One publish job: status, the video link when published, a
    readable error + Retry when failed. The job's owner, or an admin."""
    job = publish_jobs_mod.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Publish job not found: {job_id}.")
    user_email = _signed_in_email(authorization, x_user_email)
    if user_email:
        if job.get("user_id") != user_email:
            raise HTTPException(status_code=403, detail="This publish job belongs to another account.")
    elif not _admin_token_valid(request):
        raise HTTPException(status_code=401, detail="Sign in required.")
    return {"job": job}


@app.get("/api/publish/jobs")
def list_publish_jobs(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    """My publish jobs, newest first. A pure admin call lists all jobs."""
    user_email = _signed_in_email(authorization, x_user_email)
    if user_email:
        jobs = publish_jobs_mod.list_jobs_for_user(user_email)
    elif _admin_token_valid(request):
        jobs = publish_jobs_mod.list_all_jobs()
    else:
        raise HTTPException(status_code=401, detail="Sign in required.")
    return {"jobs": jobs}


@app.get("/api/clips/{clip_id}/publish-jobs")
def list_clip_publish_jobs(
    clip_id: str,
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    """Publish jobs for one clip, plus what the publish dialog needs:
    the YouTube audit status (pending -> the dialog warns uploads may
    be forced private), whether auto-post is on, whether the caller's
    plan allows it, and today's quota use."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    project = projects_mod.get_project(project_id)
    user_email = _signed_in_email(authorization, x_user_email)
    _check_clip_owner(project, user_email)
    settings = publish_settings_mod.get_settings()
    plan_ok = None
    scheduler_ok = None
    max_scheduled = None
    scheduled_count = 0
    if user_email:
        plan = subscriptions_mod.effective_plan(user_email)
        plan_ok = bool(plan.auto_post_enabled)
        scheduler_ok = bool(plan.scheduler_enabled)
        max_scheduled = plan.max_scheduled_posts
        scheduled_count = publish_jobs_mod.scheduled_count_for_user(user_email)
    return {
        "clip_id": clip_id,
        "jobs": publish_jobs_mod.list_jobs_for_clip(clip_id),
        "youtube_audit_status": settings.get("youtube_audit_status") or "pending",
        "youtube_auto_post_enabled": bool(settings.get("youtube_auto_post_enabled")),
        "plan_auto_post_enabled": plan_ok,
        "quota_used_today": publish_jobs_mod.quota_used_today("youtube"),
        "quota_budget": int(settings.get("youtube_daily_quota_units") or 10000),
        "quota_reset_at": publish_jobs_mod.next_quota_reset_iso(),
        # Phase 3 — per-platform review/audit status, kill switches,
        # daily post budgets, and the scheduler gate for this user.
        "instagram_review_status": settings.get("instagram_review_status") or "pending",
        "facebook_review_status": settings.get("facebook_review_status") or "pending",
        "tiktok_audit_status": settings.get("tiktok_audit_status") or "pending",
        "instagram_auto_post_enabled": bool(settings.get("instagram_auto_post_enabled")),
        "facebook_auto_post_enabled": bool(settings.get("facebook_auto_post_enabled")),
        "tiktok_auto_post_enabled": bool(settings.get("tiktok_auto_post_enabled")),
        "scheduler_enabled": bool(settings.get("scheduler_enabled")),
        "plan_scheduler_enabled": scheduler_ok,
        "max_scheduled_posts": max_scheduled,
        "scheduled_count": scheduled_count,
        "budgets": {
            "instagram": {"posts_today": publish_jobs_mod.posts_today("instagram"),
                          "budget": int(settings.get("instagram_daily_budget_posts") or 50)},
            "facebook": {"posts_today": publish_jobs_mod.posts_today("facebook"),
                         "budget": int(settings.get("facebook_daily_budget_posts") or 30)},
            "tiktok": {"posts_today": publish_jobs_mod.posts_today("tiktok"),
                       "budget": int(settings.get("tiktok_daily_budget_posts") or 15)},
        },
    }


@app.post("/api/publish/jobs/{job_id}/retry")
def retry_publish_job(
    job_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Re-queue a failed publish job (owner only)."""
    job = publish_jobs_mod.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Publish job not found: {job_id}.")
    user_email = _identity_email(x_user_email, authorization)
    if job.get("user_id") != user_email:
        raise HTTPException(status_code=403, detail="This publish job belongs to another account.")
    try:
        return {"job": publish_jobs_mod.retry_job(job_id, user_email)}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/connections")
def admin_connections(request: Request) -> dict:
    """Connected accounts overview (admin only): how many users have
    each platform connected, publish jobs by status and by platform,
    failures with error text (no tokens), today's quota/budget use
    per platform, review/audit statuses, and the kill switches."""
    require_admin(request)
    jobs = publish_jobs_mod.list_all_jobs(limit=200)
    by_status: dict[str, int] = {}
    by_platform: dict[str, dict[str, int]] = {}
    for job in jobs:
        status = job.get("status") or "unknown"
        by_status[status] = by_status.get(status, 0) + 1
        platform = job.get("platform") or "youtube"
        per_platform = by_platform.setdefault(platform, {})
        per_platform[status] = per_platform.get(status, 0) + 1
    failures = [
        {"id": j.get("id"), "user_id": j.get("user_id"), "clip_id": j.get("clip_id"),
         "platform": j.get("platform"), "title": j.get("title"),
         "error_code": j.get("error_code"),
         "error_message": j.get("error_message"), "attempts": j.get("attempts"),
         "created_at": j.get("created_at"), "updated_at": j.get("updated_at")}
        for j in jobs if j.get("status") == "failed"
    ][:20]
    settings = publish_settings_mod.get_settings()
    quotas = {
        "youtube": {
            "platform": "youtube",
            "date": publish_jobs_mod.quota_day(),
            "units_used": publish_jobs_mod.quota_used_today("youtube"),
            "budget": int(settings.get("youtube_daily_quota_units") or 10000),
            "unit_cost": publish_jobs_mod.UPLOAD_COST,
            "reset_at": publish_jobs_mod.next_quota_reset_iso(),
        },
        "instagram": {
            "platform": "instagram",
            "date": publish_jobs_mod.quota_day(),
            "posts_today": publish_jobs_mod.posts_today("instagram"),
            "budget": int(settings.get("instagram_daily_budget_posts") or 50),
            "reset_at": publish_jobs_mod.next_utc_day_reset_iso(),
        },
        "facebook": {
            "platform": "facebook",
            "date": publish_jobs_mod.quota_day(),
            "posts_today": publish_jobs_mod.posts_today("facebook"),
            "budget": int(settings.get("facebook_daily_budget_posts") or 30),
            "reset_at": publish_jobs_mod.next_utc_day_reset_iso(),
        },
        "tiktok": {
            "platform": "tiktok",
            "date": publish_jobs_mod.quota_day(),
            "posts_today": publish_jobs_mod.posts_today("tiktok"),
            "budget": int(settings.get("tiktok_daily_budget_posts") or 15),
            "reset_at": publish_jobs_mod.next_utc_day_reset_iso(),
        },
    }
    return {
        "connections": connections_mod.count_connections(),
        "jobs_by_status": by_status,
        "jobs_by_platform": by_platform,
        "failures": failures,
        "quota": quotas["youtube"],
        "quotas": quotas,
        "settings": settings,
        "meta_configured": bool(meta_oauth_mod.get_client().get("configured")),
        "tiktok_configured": bool(tiktok_publish_mod.get_client().get("client_key")
                                  and tiktok_publish_mod.get_client().get("client_secret")),
    }


@app.get("/api/admin/filler-words")
def admin_list_filler_words(request: Request) -> dict:
    """Filler-word lists per language (admin only). Hindi and Telugu
    start empty — the UI shows 'Beta' for them until words are added."""
    require_admin(request)
    words = filler_words_mod.all_words()
    langs = sorted(set(list(words) + ["en", "hi", "te"]))
    return {
        "words": {lang: filler_words_mod.list_words(lang) for lang in langs},
        "beta": {lang: filler_words_mod.is_beta(lang) for lang in langs},
    }


@app.patch("/api/admin/filler-words/{language}")
def admin_set_filler_words(language: str, body: FillerWordsUpdate, request: Request) -> dict:
    """Replace one language's filler list (admin only, audited)."""
    admin_email = require_admin(request)
    try:
        updated = filler_words_mod.set_words(language, body.words)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "filler_words_updated", f"Filler words for '{language.lower()}' set ({len(updated)} words).", admin_email)
    return {"language": language.lower(), "words": updated}


@app.get("/api/admin/publish-settings")
def admin_get_publish_settings(request: Request) -> dict:
    """Publish + cleaning settings (admin only)."""
    require_admin(request)
    return {"settings": publish_settings_mod.get_settings()}


@app.patch("/api/admin/publish-settings")
def admin_set_publish_settings(body: PublishSettingsUpdate, request: Request) -> dict:
    """Change publish + cleaning settings (admin only, audited).
    The kill switch lives here: youtube_auto_post_enabled off
    rejects new publish jobs."""
    admin_email = require_admin(request)
    patch = body.model_dump(exclude_none=True)
    if not patch:
        raise HTTPException(status_code=422, detail="Provide at least one setting to change.")
    try:
        settings = publish_settings_mod.update_settings(patch)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "publish_settings_updated", f"Publish settings updated ({', '.join(sorted(patch))}).", admin_email)
    return {"settings": settings}


@app.get("/api/publish/instagram/accounts")
def instagram_accounts() -> dict:
    """Linked Instagram accounts that ShortSage can publish Reels to."""
    accounts = instagram_publish_mod.list_accounts()
    return {"connected": bool(accounts), "accounts": accounts}


@app.post("/api/clips/{clip_id}/publish/instagram")
def publish_clip_instagram(
    clip_id: str,
    body: InstagramPublishRequest,
    request: Request,
) -> dict:
    _enforce_flag("publishing")
    """Post one rendered clip as an Instagram Reel to the chosen linked
    account. 501 when no Instagram account is linked. The user pressed
    Publish for this clip with the account and caption shown — that
    press is the request to post."""
    require_admin(request)
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    if clip.get("status") != "done":
        raise HTTPException(status_code=422, detail="Only a finished clip can be published.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    try:
        result = instagram_publish_mod.publish_reel(
            str(path), body.account_id, body.caption or str(clip.get("title") or ""),
        )
    except ValueError as e:
        message = str(e)
        status = 501 if "not connected" in message else 422
        raise HTTPException(status_code=status, detail=message) from e
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=str(result.get("error") or "Instagram refused the post."))
    return result


@app.get("/api/publish/facebook/status")
def facebook_status() -> dict:
    """Whether Facebook publishing is connected, and which Pages the
    user manages (personal Reels + Page Reels)."""
    return facebook_publish_mod.status()


@app.post("/api/clips/{clip_id}/publish/facebook")
def publish_clip_facebook(
    clip_id: str,
    body: FacebookPublishRequest,
    request: Request,
) -> dict:
    _enforce_flag("publishing")
    """Post one rendered clip as a Facebook Reel — to the personal
    profile or to a managed Page. 501 when no Facebook account is
    linked. The user pressed Publish for this clip with the destination
    and caption shown — that press is the request to post."""
    require_admin(request)
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    if clip.get("status") != "done":
        raise HTTPException(status_code=422, detail="Only a finished clip can be published.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    try:
        result = facebook_publish_mod.publish_reel(
            str(path), body.destination, body.caption or str(clip.get("title") or ""),
        )
    except ValueError as e:
        message = str(e)
        status = 501 if "not connected" in message else 422
        raise HTTPException(status_code=status, detail=message) from e
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=str(result.get("error") or "Facebook refused the post."))
    return result


# --- Opus-style publishing: TikTok ---------------------------------------
# The OAuth client + refresh token are the channel owner's (the admin's).
# No real upload happens without stored tokens — the endpoint returns
# 501 instead of faking a publish. Default privacy is SELF_ONLY
# ("Only me") — the app never publishes publicly without being told.

@app.post("/api/admin/publish/tiktok/client")
def admin_set_tiktok_client(
    body: TiktokClientRequest,
    request: Request,
) -> dict:
    """Store the TikTok OAuth client (client key + client secret from
    the ShortSage app at developers.tiktok.com) for TikTok publishing.
    The secret is write-only — no GET ever returns it."""
    admin_email = require_admin(request)
    try:
        result = tiktok_publish_mod.set_client(body.client_key, body.client_secret)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Values never logged — only that the client was (re)saved.
    admin_audit_mod.log_admin_event("tiktok_client_saved", "TikTok OAuth client saved (client key + client secret replaced, stored 0600).", admin_email)
    return result


@app.get("/api/publish/tiktok/auth-url")
def tiktok_auth_url(
    request: Request,
) -> dict:
    """TikTok consent URL (video.publish scope). The admin opens it,
    signs in with the TikTok account, and copies the code from the
    redirect address bar."""
    require_admin(request)
    try:
        return {"auth_url": tiktok_publish_mod.build_auth_url()}
    except ValueError as e:
        raise HTTPException(status_code=501, detail=str(e)) from e


@app.post("/api/publish/tiktok/exchange")
def tiktok_exchange(
    body: TiktokExchangeRequest,
    request: Request,
) -> dict:
    """Exchange the pasted auth code for tokens. The refresh token is
    stored 0600 — the app can upload from then on without another
    sign-in."""
    admin_email = require_admin(request)
    try:
        result = tiktok_publish_mod.exchange_code(body.code)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("tiktok_connected", f"TikTok account connected (account: {result.get('account_name') or 'unknown'}; tokens stored 0600).", admin_email)
    return {"connected": True, "account_name": result.get("account_name") or ""}


@app.get("/api/publish/tiktok/status")
def tiktok_status() -> dict:
    """Whether TikTok publishing is set up (client saved) and connected
    (account signed in)."""
    return tiktok_publish_mod.status()


@app.get("/api/connections/tiktok/auth-url")
def my_tiktok_auth_url(user_email: str = Depends(_identity_email)) -> dict:
    """TikTok consent URL for THIS user's TikTok account (video.publish
    scope). The user opens it, signs in, and pastes the code to POST
    /api/connections/tiktok/exchange."""
    try:
        return {"auth_url": tiktok_publish_mod.build_auth_url()}
    except ValueError as e:
        raise HTTPException(status_code=501, detail=str(e)) from e


@app.post("/api/connections/tiktok/exchange")
def my_tiktok_exchange(body: TiktokExchangeRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Exchange the pasted TikTok auth code for tokens stored under
    THIS user's account only. The refresh token is never returned."""
    try:
        result = tiktok_publish_mod.exchange_code_for_user(user_email, body.code)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"connected": True, "account_name": result.get("account_name") or ""}


@app.post("/api/clips/{clip_id}/publish/tiktok")
def publish_clip_tiktok(
    clip_id: str,
    body: TiktokPublishRequest,
    request: Request,
) -> dict:
    _enforce_flag("publishing")
    """Publish one rendered clip to TikTok as a Direct Post. Default
    privacy is SELF_ONLY ("Only me"). 501 when TikTok is not set up
    or not connected yet. The user pressed Publish for this clip with
    the title and privacy shown — that press is the request to post.
    The returned status is "published" only when TikTok says
    PUBLISH_COMPLETE; "processing" means the upload is still on
    TikTok's servers."""
    require_admin(request)
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    if clip.get("status") != "done":
        raise HTTPException(status_code=422, detail="Only a finished clip can be published.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    title = body.title or str(clip.get("title") or "ShortSage clip")
    try:
        return tiktok_publish_mod.publish_video(str(path), title, body.privacy)
    except ValueError as e:
        message = str(e)
        status = 501 if ("not connected" in message or "not set up" in message) else 422
        raise HTTPException(status_code=status, detail=message) from e


@app.get("/api/social-links")
def get_social_links() -> dict:
    """The company's public social profile links shown in the footer.
    Empty string = that icon is hidden."""
    return {"links": social_links_mod.load_links()}


@app.patch("/api/admin/social-links")
def update_social_links(
    body: SocialLinksUpdate,
    request: Request,
) -> dict:
    """Admin sets the footer social links (YouTube / Instagram /
    Twitter / Facebook). Any field left empty hides that icon."""
    admin_email = require_admin(request)
    changed = body.model_dump(exclude_none=True)
    try:
        links = social_links_mod.save_links(changed)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("social_links_updated", f"Footer social links updated ({', '.join(sorted(changed)) or 'cleared'}).", admin_email)
    return {"links": links}


# --- Phase 5: clip editor (trim / reorder) + download centre -----------

@app.post("/api/clips/{clip_id}/trim", status_code=202)
def trim_clip(
    clip_id: str,
    body: TrimClipRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Trim one rendered clip to a new start/end and re-render it from
    the source video (same ratio, captions, quality cap, watermark).
    202 means "queued" — poll the returned job; the clip keeps its id
    and download links, and a failed trim leaves the original clip
    untouched. Bounds are 422s, never silent clamps. Phase 6: the
    trimmed minutes are reserved before work starts and only
    committed when the trim succeeds (no new clip is charged)."""
    _enforce_flag("rendering")
    user_email = _identity_email(x_user_email, authorization)
    # Quality multiplier on ACTUAL output minutes (2026-11-23): the
    # trim re-renders from the project source at min(source, plan
    # cap) — never upscaled — so the multiplier follows the real
    # output quality of THAT source, not the old clip's dims and not
    # the plan alone. Look the clip up BEFORE reserving, so a missing
    # clip is a 404 with no hold created at all.
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    # Fair-use safety limits (2026-11-23): a trim is a re-render of
    # the same clip — the per-clip re-render cap, daily clip cap and
    # render-seconds budget all apply. A trim never re-runs
    # transcription and never charges transcription minutes.
    try:
        _trim_safety = usage_limits_mod.check_render_safety(
            user_email, _pid, [{"title": _clip.get("title") or clip_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    _q = _project_quality(_project, user_email, ratio_id=_clip.get("ratio") or None)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(max(0.0, float(body.end) - float(body.start)) / 60 * quality_mult, 2)
    reservation = None
    try:
        # Weekly-only: no monthly credits reserve (see render).
        reservation = _reserve_credits_or_none(
            user_email, est_minutes,
            0, reason="trim", ref=clip_id, multiplier=quality_mult)
    except ValueError as e:
        usage_limits_mod.drop_claim(_trim_safety.get("claim_id"))
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = clips_editor_mod.trigger_trim(
            clip_id,
            user_email=user_email,
            start=body.start,
            end=body.end,
            reservation_id=reservation["id"] if reservation else None,
        )
        # Honest estimate: the MULTIPLIED minutes this trim will cost,
        # the real output quality, and what the balance covers at it.
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        return result
    except ValueError as e:
        if reservation is not None:
            credits_mod.release(reservation["id"])
        usage_limits_mod.drop_claim(_trim_safety.get("claim_id"))
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/clips/{clip_id}/caption-lines")
def get_clip_caption_lines(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Editable caption lines for a clip: the stored edit when one
    exists, else lines derived from the transcript (word-grouped
    when word timestamps are usable, sentence lines otherwise).
    Times are clip-relative (0 = clip start)."""
    try:
        lines = clips_editor_mod.get_caption_lines(clip_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    _pid, _clip = render_mod.find_clip(clip_id)
    style = caption_style_mod.get_caption_style()
    if _clip is not None and isinstance(_clip.get("caption_style"), dict):
        style = {**style, **_clip["caption_style"]}
    return {
        "clip_id": clip_id,
        "lines": lines,
        "style": style,
        "caption_mode": (_clip or {}).get("caption_mode", "sentence"),
        "caption_fallback": (_clip or {}).get("caption_fallback", ""),
        "word_captions_enabled": flags_mod.is_enabled("word_captions"),
    }


class CaptionLineWord(BaseModel):
    start: float
    end: float
    word: str


class CaptionLineUpdate(BaseModel):
    start: float
    end: float
    text: str
    words: list[CaptionLineWord] = []


class CaptionLinesUpdate(BaseModel):
    lines: list[CaptionLineUpdate]


@app.put("/api/clips/{clip_id}/caption-lines")
def save_clip_caption_lines(clip_id: str, body: CaptionLinesUpdate, user_email: str = Depends(_identity_email)) -> dict:
    """Save edited caption lines for a clip (edit text and timing,
    split and merge lines — the client sends the new line list).
    Lines are validated (inside the clip, ordered, non-empty) — a
    bad line is a 422. Saving lines does not re-render; call the
    restyle endpoint to burn them in."""
    try:
        lines = clips_editor_mod.save_caption_lines(
            clip_id, [ln.model_dump() for ln in body.lines])
    except ValueError as e:
        msg = str(e)
        if msg.startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=msg) from e
        raise HTTPException(status_code=422, detail=msg) from e
    return {"clip_id": clip_id, "lines": lines}


class RestyleClipRequest(BaseModel):
    style: dict = {}


@app.post("/api/clips/{clip_id}/restyle", status_code=202)
def restyle_clip(
    clip_id: str,
    body: RestyleClipRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Re-render one rendered clip with a new caption style (and the
    clip's saved caption lines when edited). 202 means "queued" —
    poll the returned job. This is a re-render ONLY: it never starts
    a transcription and never charges transcription minutes — the
    transcript comes from the stored analysis. A failed restyle
    leaves the original clip untouched. Same safety + minutes
    handling as a trim (it is a re-render of the same clip)."""
    _enforce_flag("rendering")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        _restyle_safety = usage_limits_mod.check_render_safety(
            user_email, _pid, [{"title": _clip.get("title") or clip_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    _q = _project_quality(_project, user_email, ratio_id=_clip.get("ratio") or None)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(max(0.0, float(_clip.get("duration_sec") or 0)) / 60 * quality_mult, 2)
    reservation = None
    try:
        # Weekly-only: no monthly credits reserve (see render).
        reservation = _reserve_credits_or_none(
            user_email, est_minutes,
            0, reason="restyle", ref=clip_id, multiplier=quality_mult)
    except ValueError as e:
        usage_limits_mod.drop_claim(_restyle_safety.get("claim_id"))
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = clips_editor_mod.trigger_restyle(
            clip_id,
            user_email=user_email,
            style=body.style or {},
            reservation_id=reservation["id"] if reservation else None,
        )
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        return result
    except ValueError as e:
        if reservation is not None:
            credits_mod.release(reservation["id"])
        usage_limits_mod.drop_claim(_restyle_safety.get("claim_id"))
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/clips/{clip_id}/clean/preview")
def preview_clip_clean(
    clip_id: str,
    body: CleanClipRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Detection only: how many seconds would be removed, the original
    versus cleaned length, and any warnings (too short, capped). No
    render, no new clip, no minutes. The clip's language decides
    whether filler removal is 'Beta' (Hindi/Telugu lists start empty
    and remove nothing)."""
    _enforce_flag("clip_cleaning")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_clip_owner(_project, user_email)
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be cleaned — this one did not finish rendering.")
    try:
        return clip_clean_mod.preview_clean(
            _pid, clip_id, body.remove_silence, body.remove_fillers, body.strength)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/clips/{clip_id}/clean", status_code=202)
def clean_clip(
    clip_id: str,
    body: CleanClipRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Clean one rendered clip (remove silences and/or filler words)
    and render a NEW clip from it; the original stays untouched so
    the user can switch back. 202 means "queued" — poll the returned
    job. A clean is a re-render only: it never re-transcribes and
    never charges processing minutes (same handling as a restyle).
    A failed clean leaves the original clip untouched."""
    _enforce_flag("clip_cleaning")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_clip_owner(_project, user_email)
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be cleaned — this one did not finish rendering.")
    try:
        _clean_safety = usage_limits_mod.check_render_safety(
            user_email, _pid, [{"title": _clip.get("title") or clip_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        # No minutes are reserved or charged for a clean: the clip's
        # minutes were charged once, at analyze — a clean only
        # re-renders from the stored transcript (same as a restyle
        # under the weekly-only limits). The safety claim above is
        # the only guard (re-render caps), dropped on failure.
        return clip_clean_mod.trigger_clean(
            clip_id,
            user_email=user_email,
            remove_silence=body.remove_silence,
            remove_fillers=body.remove_fillers,
            strength=body.strength,
        )
    except ValueError as e:
        usage_limits_mod.drop_claim(_clean_safety.get("claim_id"))
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/clips/{clip_id}/clean/undo")
def undo_clip_clean(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Undo a clean: delete the cleaned clip and return the original.
    The original was never touched, so this always restores it."""
    _enforce_flag("clip_cleaning")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_clip_owner(_project, user_email)
    try:
        return clip_clean_mod.undo_clean(clip_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.patch("/api/projects/{project_id}/clips/order")
def reorder_project_clips(project_id: str, body: ReorderClipsRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Set the display order of a project's clips. The list must be
    every clip id exactly once — anything else is a 422."""
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    try:
        clips = clips_editor_mod.reorder_clips(project_id, body.clip_ids)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"project_id": project_id, "clips": clips}


@app.get("/api/projects/{project_id}/download-all")
def download_all_clips(project_id: str, user_email: str = Depends(_identity_email)):
    """Download every rendered clip as one ZIP (MP4 + SRT each,
    in display order). 422 when nothing has rendered yet."""
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    try:
        made = clips_editor_mod.build_download_zip(project_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return FileResponse(
        made["path"],
        media_type="application/zip",
        filename=made["filename"],
    )


# --- Clip combiner: join rendered clips into ONE video ---------------

@app.post("/api/projects/{project_id}/combine", status_code=202)
def combine_project_clips(
    project_id: str,
    body: CombineClipsRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Combine rendered clips into one MP4 (+ one SRT with shifted
    timestamps), in the given order. 202 means "queued" — poll the
    returned job. The original clips are never changed. Unknown
    project is 404; a bad pick (fewer than 2, duplicates, a clip
    that did not finish) is 422. Phase 6: the combined minutes are
    reserved before work starts and only committed when the combine
    succeeds (no new clip is charged)."""
    _enforce_flag("rendering")
    user_email = _identity_email(x_user_email, authorization)
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    clips = render_mod.list_clips(project_id)
    by_id = {c.get("id"): c for c in clips}
    # Quality multiplier on ACTUAL output minutes (2026-11-23): the
    # combine re-renders from the project source at min(source, plan
    # cap) — never upscaled — so the multiplier follows the real
    # output quality of THAT source, not the plan alone. The ratio
    # is the first picked clip's ratio (all clips in a project share
    # one ratio in practice); the long side — and therefore the
    # multiplier — does not depend on the ratio.
    _ratio = None
    for _cid in body.clip_ids:
        _r = (by_id.get(_cid) or {}).get("ratio")
        if _r:
            _ratio = _r
            break
    _q = _project_quality(project, user_email, ratio_id=_ratio)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(sum(max(0.0, float((by_id.get(cid) or {}).get("duration_sec") or 0)) for cid in body.clip_ids) / 60 * quality_mult, 2)
    reservation = None
    try:
        # Weekly-only: no monthly credits reserve (see render).
        reservation = _reserve_credits_or_none(user_email, est_minutes, 0, reason="combine", ref=project_id, multiplier=quality_mult)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = combine_mod.trigger_combine(
            project_id,
            user_email=user_email,
            clip_ids=body.clip_ids,
            title=body.title,
            reservation_id=reservation["id"] if reservation else None,
        )
        # Honest estimate: the MULTIPLIED minutes this combine will cost,
        # the real output quality, and what the balance covers at it.
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        return result
    except ValueError as e:
        if reservation is not None:
            credits_mod.release(reservation["id"])
        if str(e) == "Project not found.":
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}/combined")
def list_combined_videos(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Combined videos for a project, newest first."""
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    return {"project_id": project_id, "combined": combine_mod.list_combined(project_id)}


@app.get("/api/combined/{combined_id}/download")
def download_combined_video(combined_id: str, user_email: str = Depends(_identity_email)):
    """Download one combined video as an MP4 file."""
    _pid, item = combine_mod.find_combined(combined_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Combined video not found: {combined_id}.")
    path = combine_mod.COMBINED_DIR.parent / "clips" / item["project_id"] / f"{combined_id}.mp4"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Combined video file is missing.")
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"{item.get('title') or combined_id}.mp4",
    )


@app.get("/api/combined/{combined_id}/srt")
def download_combined_srt(combined_id: str, user_email: str = Depends(_identity_email)):
    """Download the combined video's subtitle file."""
    _pid, item = combine_mod.find_combined(combined_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Combined video not found: {combined_id}.")
    path = combine_mod.COMBINED_DIR.parent / "clips" / item["project_id"] / f"{combined_id}.srt"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Combined subtitle file is missing.")
    return FileResponse(
        path,
        media_type="text/plain",
        filename=f"{item.get('title') or combined_id}.srt",
    )


# --- Admin login (separate page, email + password) ------------------------

@app.post("/api/admin/login")
def admin_login(body: AdminLoginRequest, request: Request, response: Response) -> dict:
    """Separate admin login for /handrika/login. Checks the single
    admin email + password (PBKDF2 hash, never stored in plaintext)
    and starts a 24-hour admin session: the session is set as an
    HttpOnly cookie, so the browser sends it automatically on every
    admin request — in every tab — until it expires or the admin
    logs out. The token is NEVER returned in the response body
    (M7): the body carries only the email + expiry. Wrong
    email/password gives the same 401 either way; 5 wrong attempts
    lock logins for 10 minutes (429). No admin credential set up
    yet -> 501. A state-changing login from a foreign origin is
    refused (CSRF guard)."""
    _enforce_admin_csrf(request)
    if not admin_auth_mod.admin_configured():
        raise HTTPException(status_code=501, detail="Admin login is not set up yet — the admin credential has not been created.")
    ok, retry_after, message = admin_auth_mod.login_attempt(body.email, body.password)
    if not ok:
        if retry_after > 0:
            raise HTTPException(status_code=429, detail=message, headers={"Retry-After": str(retry_after)})
        # Wrong password (not the lockout): an abuse signal for review.
        anticheat_mod.record_event(
            "failed_admin_login", anticheat_mod.email_key(body.email),
            "Failed admin login attempt")
        raise HTTPException(status_code=401, detail=message)
    session = admin_auth_mod.create_admin_session(body.email)
    if session is None:
        raise HTTPException(status_code=501, detail="Admin access is not configured — set ADMIN_TOKEN in the backend environment.")
    response.set_cookie(
        ADMIN_SESSION_COOKIE, session["token"], max_age=session["expires_in"],
        httponly=True, secure=True, samesite="none", path="/")
    admin_audit_mod.log_admin_event("admin_login_success", f"Admin signed in ({body.email}).", body.email)
    return {"email": session["email"], "expires_in": session["expires_in"]}


@app.post("/api/admin/logout")
def admin_logout(request: Request, response: Response) -> dict:
    """End the admin session: the session token is revoked
    server-side (a copied token stops working at once — M3) and the
    session cookie is cleared. The frontend calls this on Log out;
    it never needs a token. A state-changing logout from a foreign
    origin is refused (CSRF guard)."""
    _enforce_admin_csrf(request)
    token = request.cookies.get(ADMIN_SESSION_COOKIE)
    if token:
        admin_auth_mod.revoke_admin_session(token)
    response.delete_cookie(ADMIN_SESSION_COOKIE, path="/", samesite="none", secure=True)
    return {"ok": True}


@app.get("/api/admin/me")
def admin_me(request: Request) -> dict:
    """Who the current admin session belongs to (for the /handrika
    pages to show "Signed in as ..."). 401 without a valid session
    cookie."""
    email = require_admin(request)
    return {"email": email, "via": "session"}


@app.get("/api/admin/ai")
def get_ai_settings(request: Request) -> dict:
    """Admin-only: whether the AI highlight provider is configured.
    The key itself is never returned."""
    require_admin(request)
    return {
        # Configured means ANY provider source works: a stored key OR
        # the connected credential (gemini_connector). Checking only
        # the stored key would lie while analysis returns highlights.
        "configured": ai_providers_mod.get_provider().configured(),
        "openrouter_configured": ai_providers_mod.OpenRouterProvider().configured(),
        "custom_providers": len([p for p in custom_ai_mod.load_providers() if p.get("enabled", True)]),
        "model": ai_providers_mod.DEFAULT_MODEL,
    }


@app.patch("/api/admin/ai")
def update_ai_settings(body: AiSettingsUpdate, request: Request) -> dict:
    """Admin-only: store an AI provider key (0600 secret file, never
    returned by any GET). `api_key` is the primary provider key;
    `openrouter_api_key` is the free fallback key, used only when the
    primary fails. Without either, analysis still delivers the
    transcript and picks clips with the on-device rule."""
    admin_email = require_admin(request)
    if body.api_key is None and body.openrouter_api_key is None:
        raise HTTPException(status_code=422, detail="Provide api_key or openrouter_api_key.")
    try:
        if body.api_key is not None:
            ai_providers_mod.set_gemini_api_key(body.api_key)
        if body.openrouter_api_key is not None:
            ai_providers_mod.set_openrouter_api_key(body.openrouter_api_key)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    which = []
    if body.api_key is not None:
        which.append("Gemini")
    if body.openrouter_api_key is not None:
        which.append("OpenRouter")
    # Key values never logged — only which provider key was saved.
    admin_audit_mod.log_admin_event("ai_keys_saved", f"AI provider key saved ({' + '.join(which)}; values never logged).", admin_email)
    return {"detail": "AI provider key saved.", "configured": True}


# --- Custom AI providers (admin-managed, OpenAI-compatible) ------------
# Any key + model + base URL the admin adds from /handrika/ai. Keys
# live in a 0600 secret file and are never returned by any GET. The
# chain tries them in priority order after OpenRouter and before the
# local rule picker; each is tried once — a failure moves on.

@app.get("/api/admin/ai/custom")
def list_custom_providers(request: Request) -> dict:
    """Admin-only: the custom providers in chain order. No keys —
    the list view only says whether a key is stored."""
    require_admin(request)
    return {"providers": [custom_ai_mod.public_view(p) for p in custom_ai_mod.load_providers()]}


@app.post("/api/admin/ai/custom", status_code=201)
def add_custom_provider(body: CustomProviderCreate, request: Request) -> dict:
    """Admin-only: add a custom provider. A duplicate name is a 409;
    a bad URL/model/key is a 422. Saving does not test the provider
    — use the test endpoint to check it answers."""
    admin_email = require_admin(request)
    if custom_ai_mod.find_by_name(body.name) is not None:
        raise HTTPException(status_code=409, detail=f"A custom provider named '{body.name.strip()}' already exists.")
    try:
        provider = custom_ai_mod.add_provider(body.name, body.base_url, body.model, body.api_key, body.enabled)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("custom_provider_added", f"Custom AI provider '{body.name}' added (model {body.model}).", admin_email)
    return {"provider": custom_ai_mod.public_view(provider)}


@app.patch("/api/admin/ai/custom/{provider_id}")
def update_custom_provider(provider_id: str, body: CustomProviderUpdate, request: Request) -> dict:
    """Admin-only: rename, re-point, change the model, replace the
    key, or enable/disable a custom provider. `api_key: None` keeps
    the stored key."""
    admin_email = require_admin(request)
    existing = custom_ai_mod.get_provider(provider_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Custom provider not found.")
    if body.name is not None and custom_ai_mod.find_by_name(body.name, exclude_id=provider_id) is not None:
        raise HTTPException(status_code=409, detail=f"A custom provider named '{body.name.strip()}' already exists.")
    patch = {k: v for k, v in {
        "name": body.name, "base_url": body.base_url, "model": body.model,
        "api_key": body.api_key, "enabled": body.enabled,
    }.items() if v is not None}
    if not patch:
        raise HTTPException(status_code=422, detail="Nothing to update.")
    try:
        updated = custom_ai_mod.update_provider(provider_id, patch)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("custom_provider_updated", f"Custom AI provider '{existing.get('name')}' updated ({', '.join(sorted(patch))}).", admin_email)
    return {"provider": custom_ai_mod.public_view(updated)}


@app.delete("/api/admin/ai/custom/{provider_id}")
def delete_custom_provider(provider_id: str, request: Request) -> dict:
    """Admin-only: delete a custom provider and its stored key."""
    admin_email = require_admin(request)
    if not custom_ai_mod.delete_provider(provider_id):
        raise HTTPException(status_code=404, detail="Custom provider not found.")
    admin_audit_mod.log_admin_event("custom_provider_deleted", f"Custom AI provider {provider_id} deleted (stored key removed).", admin_email)
    return {"detail": "Custom provider deleted."}


@app.post("/api/admin/ai/custom/reorder")
def reorder_custom_providers(body: CustomProviderReorder, request: Request) -> dict:
    """Admin-only: set the chain order. The body must list every
    provider id exactly once, in the order they should be tried."""
    admin_email = require_admin(request)
    try:
        ordered = custom_ai_mod.reorder_providers(body.ids)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("custom_providers_reordered", f"Custom AI provider chain reordered ({len(body.ids)} providers).", admin_email)
    return {"providers": [custom_ai_mod.public_view(p) for p in ordered]}


@app.post("/api/admin/ai/custom/{provider_id}/test")
def test_custom_provider(provider_id: str, request: Request) -> dict:
    """Admin-only: send a tiny live request to one custom provider
    with its stored key and report honestly whether it answered.
    The result is stored on the provider record (last tested)."""
    admin_email = require_admin(request)
    if custom_ai_mod.get_provider(provider_id) is None:
        raise HTTPException(status_code=404, detail="Custom provider not found.")
    result = custom_ai_mod.test_provider(provider_id)
    admin_audit_mod.log_admin_event("custom_provider_tested", f"Custom AI provider {provider_id} tested (ok={result.get('ok')}).", admin_email)
    return result


# --- Cloudflare Turnstile bot protection ----------------------------------
# The site key is public by design (the widget needs it); the secret
# is never returned by any GET. Until both keys are set the bot check
# does not run anywhere — login/register/forgot-password work with no
# token, and the frontend renders no widget.

@app.get("/api/auth/turnstile/site-key")
def turnstile_site_key() -> dict:
    """Public: the Turnstile site key for the login/register widget,
    or null when Turnstile is not active (no keys, or the admin
    switch is off) — then no widget renders."""
    return {"site_key": turnstile_mod.get_site_key() if turnstile_mod.active() else None}


@app.get("/api/admin/security/turnstile")
def get_turnstile_settings(request: Request) -> dict:
    """Admin-only: whether Turnstile is configured, whether each
    key is set, and whether the admin switch is on. Values are
    never returned."""
    require_admin(request)
    return {
        "configured": turnstile_mod.configured(),
        "enabled": turnstile_mod.is_enabled(),
        "site_key_set": turnstile_mod.get_site_key() is not None,
        "secret_set": turnstile_mod.get_secret_key() is not None,
    }


@app.patch("/api/admin/security/turnstile")
def update_turnstile_settings(body: TurnstileSettingsUpdate, request: Request) -> dict:
    """Admin-only: save the Turnstile site key and/or secret key,
    and/or flip the on/off switch. The secret is stored in a 0600
    file and never returned. The bot check only runs once BOTH keys
    are set AND the switch is on."""
    admin_email = require_admin(request)
    if body.site_key is None and body.secret_key is None and body.enabled is None:
        raise HTTPException(status_code=422, detail="Provide site_key, secret_key, or enabled.")
    try:
        if body.site_key is not None:
            turnstile_mod.set_site_key(body.site_key)
        if body.secret_key is not None:
            turnstile_mod.set_secret_key(body.secret_key)
        if body.enabled is not None:
            turnstile_mod.set_enabled(body.enabled)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    parts = []
    if body.site_key is not None:
        parts.append("site key saved")
    if body.secret_key is not None:
        parts.append("secret saved")
    if body.enabled is not None:
        parts.append(f"switch {'on' if body.enabled else 'off'}")
    # Key values never logged.
    admin_audit_mod.log_admin_event("turnstile_updated", f"Turnstile settings saved ({'; '.join(parts)}).", admin_email)
    return {"detail": "Turnstile settings saved.", "configured": turnstile_mod.configured(), "enabled": turnstile_mod.is_enabled()}


# --- Phase 2: upload + storage + queue --------------------------------------



@app.post("/api/upload", status_code=202)
async def upload_video(
    request: Request,
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
    plan_slug: str = Form(default="starter"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Upload a video (mp4/mov/webm). The file is streamed to storage,
    validated (extension + MIME + plan size cap), and a real job is
    queued for ffprobe validation — 202 means "stored and queued",
    NOT "processed". Poll GET /api/jobs/{id}/progress (or watch the
    dashboard) for the real validation result. Rate-limited: 5
    uploads/hour per user (see rate_limits.py)."""
    user_email = _identity_email(x_user_email, authorization)
    _enforce_anticheat(email=user_email, ip=rate_limits_mod.client_ip(request))
    _enforce_flag("uploads")
    # Phase 6: the plan comes from the user's subscription, never
    # from the form's plan_slug (validated only — an unknown slug is
    # still a 422, and an SQL-injection slug never reaches a lookup).
    _validate_requested_plan(plan_slug)
    plan_slug = _effective_plan(user_email).slug
    # Phase 6: one clip and at least a little video time are needed
    # before anything starts — 422 with a plain message when the
    # balance is empty.
    _enforce_credits(user_email, minutes_needed=0.01, clips_needed=1)
    try:
        result = await uploads_mod.accept_upload(
            file, name, plan_slug, user_email=user_email
        )
    except ValueError as e:
        msg = str(e).lower()
        if "too big" in msg or "exceed" in msg or ("over" in msg and "mb" in msg):
            anticheat_mod.record_event(
                "plan_limit_exceeded", anticheat_mod.email_key(user_email), str(e)[:200])
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Honest quality notice (2026-11-23): the upload already probed
    # the stored file, so the response carries the true source
    # resolution + real output quality on this user's plan.
    result["quality"] = _project_quality(result["project"], user_email)
    return result


@app.get("/api/jobs")
def list_jobs(status: str | None = None, limit: int = 50, user_email: str = Depends(_identity_email)) -> list[dict]:
    """All processing jobs, newest first. Optional ?status= filter
    (queued / done / failed / cancelled / paused)."""
    if status is not None and status not in ("queued", "done", "failed", "cancelled", "paused"):
        raise HTTPException(status_code=422, detail=f"Unknown job status: {status}.")
    return progress_mod.list_jobs(status=status, limit=limit)


@app.get("/api/admin/storage")
def admin_storage_status(request: Request) -> dict:
    """Which storage backend is active. R2 reports "not configured"
    until real R2 credentials exist — nothing is faked here."""
    require_admin(request)
    return storage_mod.storage_status()


@app.post("/api/admin/storage/sweep")
def admin_storage_sweep(request: Request, dry_run: bool = False) -> dict:
    """Run the expired-retention sweeper now (admin only). With
    ?dry_run=true it reports what WOULD be deleted and deletes
    nothing. Real runs audit one row per deleted project (actor
    "system") in the admin audit log."""
    admin_email = require_admin(request)
    result = storage_sweep_mod.sweep(dry_run=dry_run)
    admin_audit_mod.log_admin_event(
        "storage_sweep_run",
        f"Admin ran the storage sweep (dry_run={dry_run}): "
        f"{len(result['deleted'])} deleted, {len(result['would_delete'])} would delete, "
        f"{result['bytes_freed']} bytes freed, {len(result['errors'])} errors.",
        admin_email,
    )
    return result


@app.get("/api/admin/storage/overview")
def admin_storage_overview(request: Request) -> dict:
    """Live system-wide storage overview (admin only, read-only).

    Totals + per-user rows are computed live from disk on every call
    (see admin_storage) — never cached, never stored. The sweeper
    settings and last-sweep info come from the existing sweep module
    and audit log. No audit row is written: reading is not a
    mutation.
    """
    require_admin(request)
    return admin_storage_mod.storage_overview()


@app.get("/api/admin/storage/settings")
def admin_storage_settings_get(request: Request) -> dict:
    """Sweeper settings: enabled + sweep interval in hours."""
    require_admin(request)
    return storage_sweep_mod.get_settings()


@app.patch("/api/admin/storage/settings")
def admin_storage_settings_update(
    body: dict,
    request: Request
) -> dict:
    """Update sweeper settings (interval_hours 1–168, enabled bool).
    Takes effect on the next sweep cycle — no server restart."""
    admin_email = require_admin(request)
    try:
        updated = storage_sweep_mod.update_settings(body or {})
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "storage_sweep_settings",
        f"Sweeper settings updated: enabled={updated['enabled']}, "
        f"interval_hours={updated['interval_hours']}.",
        admin_email,
    )
    return updated


@app.get("/api/admin/queue")
def admin_queue_status(request: Request) -> dict:
    """Live in-memory queue state: pending + active jobs, capacity."""
    require_admin(request)
    return queue_mod.queue_status()


# --- Auth (stubs until Supabase) + email verification via SMTP -------------

def _enforce_device(email: str, device_id: str | None, user_agent: str | None) -> None:
    """One account per device — checked BEFORE the auth stub so the 403
    is real even while Supabase sign-in is still being wired."""
    allowed, _message = devices_mod.check_device(device_id, email, user_agent)
    if not allowed:
        # A second account trying the same device is an abuse signal
        # for the anti-cheat log (flags for review, never a verdict).
        anticheat_mod.record_event(
            "multi_account_device", anticheat_mod.device_key(device_id),
            "Second account blocked on this device")
        anticheat_mod.record_event(
            "multi_account_device", anticheat_mod.email_key(email),
            "Second account blocked on this device")
        raise HTTPException(status_code=403, detail=devices_mod.DEVICE_BLOCKED_MESSAGE)


TURNSTILE_FAILED_MESSAGE = "Please complete the security check and try again."


def _enforce_turnstile(token: str | None, request: Request) -> None:
    """Cloudflare Turnstile bot check, enforced SERVER-SIDE ONLY.
    When Turnstile is not active (no keys, or the admin switch is
    off) this is a no-op — login and register work exactly as
    before, with no token required. When it IS active, a missing or
    invalid token is a 422; the token is verified against Cloudflare
    with the secret key, never trusted from the frontend on its own."""
    if not turnstile_mod.active():
        return
    if not turnstile_mod.verify_token(token, remoteip=rate_limits_mod.client_ip(request)):
        raise HTTPException(status_code=422, detail=TURNSTILE_FAILED_MESSAGE)


@app.post("/api/auth/register")
def register(
    body: RegisterRequest,
    request: Request,
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    user_agent: str | None = Header(default=None, alias="User-Agent"),
) -> dict:
    _enforce_turnstile(body.turnstile_token, request)
    _enforce_flag("signups")
    _enforce_anticheat(email=body.email, device_id=x_device_id,
                       ip=rate_limits_mod.client_ip(request))
    # The device's owner BEFORE this registration binds it to the new
    # account — the referral same-device check needs it (by the time a
    # referral is applied below, the device is already re-bound).
    previous_device_owner = devices_mod.device_owner(x_device_id) if x_device_id else None
    _enforce_device(body.email, x_device_id, user_agent)
    # Terms agreement: registration is refused without the tick.
    if not body.agreed_to_terms:
        raise HTTPException(
            status_code=422,
            detail="You must agree to the Terms of Service and Privacy Policy to create an account.",
        )
    # Strong-password policy is enforced BEFORE the Supabase call, so a
    # weak password is a real 422 even before any account is created.
    try:
        auth_password_mod.validate_password(body.password, identity=body.email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # 4-digit recovery PIN: required while the PIN system is enabled.
    # Validated here (before Supabase) so a bad PIN is a 422 with no
    # account created; stored only after sign-up succeeds.
    pin_required = auth_methods_mod.pin_enabled()
    if pin_required:
        try:
            recovery_pin_mod.validate_pin(body.pin or "")
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    if not auth_configured():
        raise _not_configured()
    try:
        session = supabase_auth_mod.sign_up(body.email, body.password, name=body.name)
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    if pin_required and body.pin:
        recovery_pin_mod.set_pin(body.email, body.pin)
    terms_agreement_mod.record_agreement(body.email)
    # A new account is an anti-cheat signal for the IP/device it came
    # from (many accounts in 24h flags for review) — never for a lone
    # registration, which scores far below the flag threshold.
    anticheat_mod.record_event(
        "rapid_register", anticheat_mod.ip_key(rate_limits_mod.client_ip(request)),
        f"New account {body.email}")
    anticheat_mod.record_event(
        "rapid_register", anticheat_mod.device_key(x_device_id),
        f"New account {body.email}")
    anticheat_mod.record_event(
        "rapid_register", anticheat_mod.email_key(body.email), "New account registered")
    if not auth_methods_mod.email_enabled():
        # No verification step exists when email verification is off:
        # the email is confirmed at signup, so mark it verified here.
        # Without this the account stayed "unverified" forever — its
        # device binding could be stolen by re-binding, and referral
        # rewards waited on a verification that never comes.
        devices_mod.mark_verified(body.email)
    if body.referral_code:
        # Referral codes are applied server-side at signup, with the
        # registering email — never from a later unauthenticated call.
        # A bad code never blocks registration; the note says so.
        try:
            rec = referrals_mod.apply_referral(
                body.referral_code, body.email, x_device_id,
                previous_device_owner=previous_device_owner)
            settings = referrals_mod.get_settings()
            if rec.get("status") == "rewarded":
                session["detail"] = (
                    session.get("detail", "")
                    + " Referral reward credited: you earned "
                    f"{int(settings['referee_reward_credits'])} credits and "
                    f"{int(settings['referee_reward_minutes'])} minutes; your referrer earned "
                    f"{int(settings['referrer_reward_credits'])} credits and "
                    f"{int(settings['referrer_reward_minutes'])} minutes.")
                # Paid right here (email already confirmed) — bell both
                # sides, same wording as the verification path.
                notifications_mod.notify_user(
                    body.email, "referral", "Referral reward credited",
                    f"You earned {int(settings['referee_reward_credits'])} credits and "
                    f"{int(settings['referee_reward_minutes'])} minutes for signing up with a referral.",
                    "/dashboard/referrals")
                notifications_mod.notify_user(
                    rec["referrer_email"], "referral", "Referral reward credited",
                    f"Your referral signed up and verified: you earned "
                    f"{int(settings['referrer_reward_credits'])} credits and "
                    f"{int(settings['referrer_reward_minutes'])} minutes.",
                    "/dashboard/referrals")
            else:
                session["detail"] = (
                    session.get("detail", "")
                    + " Referral code applied — the reward is credited once your email is verified.")
        except ValueError as e:
            session["detail"] = session.get("detail", "") + f" Referral code could not be applied: {e}."
    return session


@app.post("/api/auth/login")
def login(
    body: LoginRequest,
    request: Request,
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    user_agent: str | None = Header(default=None, alias="User-Agent"),
) -> dict:
    # Part 6: a banned account is refused before anything else — the
    # 403 carries the ban reason + support contact, and a banned
    # login never accrues failed-login anti-cheat events.
    _enforce_not_banned(body.email)
    _enforce_turnstile(body.turnstile_token, request)
    _enforce_anticheat(email=body.email, device_id=x_device_id,
                       ip=rate_limits_mod.client_ip(request))
    _enforce_device(body.email, x_device_id, user_agent)
    if not auth_configured():
        raise _not_configured()
    try:
        session = supabase_auth_mod.sign_in(body.email, body.password)
    except supabase_auth_mod.SupabaseAuthError as e:
        anticheat_mod.record_event(
            "failed_login", anticheat_mod.email_key(body.email), "Failed login attempt")
        anticheat_mod.record_event(
            "failed_login", anticheat_mod.ip_key(rate_limits_mod.client_ip(request)),
            f"Failed login for {body.email}")
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    # A successful Supabase sign-in proves the email is confirmed
    # (unconfirmed users cannot sign in when confirmation is on, and
    # are auto-confirmed when it is off) — so the account counts as
    # verified from here on. Without this, accounts confirmed through
    # Supabase's own link never entered the local verified list, which
    # left referral rewards pending forever and device bindings
    # stealable by re-binding.
    devices_mod.mark_verified(body.email)
    return session


@app.post("/api/auth/refresh")
def refresh_auth(body: RefreshRequest) -> dict:
    """Mint a fresh session from a refresh token. The frontend calls
    this when an access token expires (401) — one retry, then it
    signs the user out. A bad/expired refresh token is a 401, never
    a new session."""
    if not auth_configured():
        raise _not_configured()
    try:
        session = supabase_auth_mod.refresh_session(body.refresh_token)
    except supabase_auth_mod.SupabaseAuthError as e:
        # GoTrue answers a dead refresh token with 400 ("Invalid
        # Refresh Token"); for our API that is an auth failure — 401,
        # so the frontend treats it as "sign in again" like any other
        # expired session.
        raise HTTPException(status_code=401 if e.status == 400 else e.status, detail=e.detail) from e
    # Part 6: a banned account cannot mint a fresh session either.
    _enforce_not_banned((session.get("user") or {}).get("email"))
    return session


@app.post("/api/auth/google")
def google_auth(body: GoogleAuthRequest) -> dict:
    """Google sign-in from a Google ID token (the browser obtains it via
    Google Sign-In). The admin switch (google_login_enabled) turns
    this on and off; when off the endpoint answers 422 and the login
    page hides the button. The Google provider is DISABLED in the
    Supabase dashboard, so until it is enabled there with OAuth
    credentials, Supabase answers 400 'Provider is not enabled' —
    passed on honestly."""
    if not auth_methods_mod.google_login_enabled():
        raise HTTPException(status_code=422, detail="Google sign-in is turned off. Use email and password to sign in.")
    if not auth_configured():
        raise _not_configured()
    try:
        session = supabase_auth_mod.sign_in_with_google_id_token(body.id_token)
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    # Part 6: the email is only known after the Google exchange, so
    # the ban check runs here — a banned account gets the same 403.
    _enforce_not_banned((session.get("user") or {}).get("email"))
    # A Google ID token proves the email belongs to the signer.
    _google_email = (session.get("user") or {}).get("email")
    if _google_email:
        devices_mod.mark_verified(_google_email)
    return session


@app.post("/api/auth/password-strength")
def password_strength(body: PasswordStrengthRequest) -> dict:
    """Strength meter: returns score/label/per-rule results. The
    password is never logged or stored — it lives only in this request."""
    return auth_password_mod.strength(body.password, identity=body.identity)


@app.post("/api/user/change-password", response_model=MessageResponse)
def change_password(body: ChangePasswordRequest) -> MessageResponse:
    """Change password. New password must pass the strong policy.
    The old password is verified by a real Supabase sign-in first;
    the new one is then written via the Admin API (service key)."""
    # Part 6: a banned account cannot change its password to get back in.
    _enforce_not_banned(body.email)
    try:
        auth_password_mod.validate_password(body.new_password, identity=body.email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if body.old_password == body.new_password:
        raise HTTPException(status_code=422, detail="New password must be different from your current password.")
    if not auth_configured():
        raise HTTPException(status_code=501, detail="Password change is not wired yet — set Supabase keys (SUPABASE_URL and SUPABASE_SERVICE_KEY) in the backend environment.")
    try:
        session = supabase_auth_mod.sign_in(body.email, body.old_password)
        user_id = (session.get("user") or {}).get("id")
        if not user_id:
            raise HTTPException(status_code=401, detail="Current password is incorrect.")
        supabase_auth_mod.update_user_password(user_id, body.new_password)
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return MessageResponse(detail="Password changed. Sign in with your new password.")


# --- Verification methods (admin toggles) ------------------------------------
# Email code ON/OFF + 4-digit PIN ON/OFF. The frontend reads the public
# flags to render the right flow; the admin flips them at /handrika.

@app.get("/api/auth/methods", response_model=AuthMethodsResponse)
def auth_methods() -> AuthMethodsResponse:
    return AuthMethodsResponse(**auth_methods_mod.load_methods())


@app.get("/api/admin/auth-methods", response_model=AuthMethodsResponse)
def admin_get_auth_methods(request: Request) -> AuthMethodsResponse:
    require_admin(request)
    return AuthMethodsResponse(**auth_methods_mod.load_methods())


@app.patch("/api/admin/auth-methods", response_model=AuthMethodsResponse)
def admin_update_auth_methods(body: AuthMethodsUpdate, request: Request) -> AuthMethodsResponse:
    admin_email = require_admin(request)
    result = AuthMethodsResponse(**auth_methods_mod.update_methods(body.email_verification_enabled, body.pin_enabled, body.google_login_enabled))
    changed = {k: v for k, v in {"email_verification": body.email_verification_enabled, "pin": body.pin_enabled, "google_login": body.google_login_enabled}.items() if v is not None}
    admin_audit_mod.log_admin_event("auth_methods_updated", f"Auth methods updated ({', '.join(f'{k}={v}' for k, v in changed.items())}).", admin_email)
    return result


# --- Forgot password: 6-digit email code and/or 4-digit PIN --------------

def _request_reset_code(email: str, timeout: float = 5.0) -> str:
    """Run password_reset.request_code() with a hard wall-clock cap.

    The send is synchronous SMTP (30s socket timeout); a slow or
    blocked mail host must never stall the endpoint — PIN recovery
    needs no SMTP at all. Runs on a daemon thread and raises
    TimeoutError when the cap is hit. The code is saved before the
    send, so a late delivery still works; the caller falls back to
    the PIN path.
    """
    outcome: dict = {}
    def _run() -> None:
        try:
            outcome["message"] = password_reset_mod.request_code(email)
        except Exception as e:  # noqa: BLE001 — re-raised by the caller
            outcome["error"] = e
    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    if thread.is_alive():
        raise TimeoutError(f"Reset-code send timed out after {timeout:g}s")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["message"]


@app.post("/api/auth/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(body: ForgotPasswordRequest, request: Request) -> ForgotPasswordResponse:
    """Always returns the same shape — never reveals whether the email
    has an account. Which methods come back depends on the admin
    toggles: PIN alone works with no SMTP at all; the email code is
    sent only when email verification is ON and SMTP is configured.
    PIN off + email off -> recovery is disabled (422). Email only +
    SMTP missing -> honest 501, no code created or faked."""
    _enforce_turnstile(body.turnstile_token, request)
    pin_on = auth_methods_mod.pin_enabled()
    email_on = auth_methods_mod.email_enabled()
    if not pin_on and not email_on:
        raise HTTPException(status_code=422, detail="Password recovery is turned off by the admin. Contact support.")
    methods: list[str] = []
    if pin_on:
        methods.append("pin")
    if email_on:
        if email_mod.smtp_configured():
            methods.append("email_code")
            try:
                message = _request_reset_code(body.email)
            except TimeoutError:
                # Slow/blocked SMTP must never stall PIN recovery.
                logger.warning("Reset-code send timed out (slow SMTP) — falling back to PIN")
                if pin_on:
                    return ForgotPasswordResponse(
                        detail="If an account exists for this email, you can reset your password with your 4-digit PIN. (The email code could not be sent right now.)",
                        methods=["pin"],
                    )
                raise HTTPException(status_code=502, detail="Could not send reset code: sending timed out.") from None
            except password_reset_mod.RateLimitedError as e:
                # The middleware's forgot-password rule (3/hour) normally
                # fires first; this is the backstop, and it carries
                # Retry-After too. But an email-code rate limit must
                # never block PIN recovery — fall back to the PIN.
                if pin_on:
                    return ForgotPasswordResponse(
                        detail="If an account exists for this email, you can reset your password with your 4-digit PIN. (Too many email codes were requested — use the PIN instead.)",
                        methods=["pin"],
                    )
                raise HTTPException(status_code=429, detail=str(e), headers={"Retry-After": "3600"}) from e
            except Exception as e:  # noqa: BLE001 — SMTP failure must not leak the code
                logger.exception("Reset-code send failed")
                if pin_on:
                    # The email code could not be sent (broken SMTP),
                    # but the PIN still works — recovery must not be
                    # blocked by a broken mail setup.
                    return ForgotPasswordResponse(
                        detail="If an account exists for this email, you can reset your password with your 4-digit PIN. (The email code could not be sent right now.)",
                        methods=["pin"],
                    )
                raise HTTPException(status_code=502, detail=f"Could not send reset code: {e}") from e
            return ForgotPasswordResponse(detail=message, methods=methods)
        if not pin_on:
            # Email is the only method and SMTP is missing: honest 501.
            raise HTTPException(status_code=501, detail="Email sending is not configured — set SMTP_HOST, SMTP_USER and SMTP_PASSWORD in the backend environment.")
    return ForgotPasswordResponse(
        detail="If an account exists for this email, you can reset your password with your 4-digit PIN. The PIN locks for 10 minutes after 5 wrong attempts.",
        methods=methods,
    )


@app.post("/api/auth/verify-pin")
def verify_pin(body: VerifyPinRequest) -> dict:
    """Verify the 4-digit recovery PIN. On success returns a
    single-use reset token (10 minutes) for reset-password. The
    failure message never says whether the email or the PIN exists."""
    ok, message, token = recovery_pin_mod.verify_pin(body.email, body.pin)
    if not ok:
        raise HTTPException(status_code=400, detail=message)
    return {"detail": message, "reset_token": token}


@app.post("/api/auth/verify-reset-code", response_model=MessageResponse)
def verify_reset_code(body: VerifyResetCodeRequest) -> MessageResponse:
    ok, message = password_reset_mod.verify_code(body.email, body.code)
    if not ok:
        raise HTTPException(status_code=400, detail=message)
    return MessageResponse(detail=message)


@app.post("/api/auth/reset-password", response_model=MessageResponse)
def reset_password(body: ResetPasswordRequest) -> MessageResponse:
    """Reset with either the verified 6-digit email code (existing
    path) or a PIN reset token from /api/auth/verify-pin. Weak new
    password -> 422 naming the missing rule; bad/expired/used
    code-or-token -> 400."""
    if body.pin_reset_token:
        if not recovery_pin_mod.burn_reset_token(body.email, body.pin_reset_token):
            raise HTTPException(status_code=400, detail="Invalid or expired PIN reset. Verify your PIN again.")
        try:
            auth_password_mod.validate_password(body.new_password, identity=body.email)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        if not auth_configured():
            return MessageResponse(detail="Password reset. You can now log in with your new password. (Note: real password storage is not wired yet — set Supabase keys; no account was changed by this test.)")
        return MessageResponse(detail="Password reset. You can now log in with your new password.")
    if not body.code:
        raise HTTPException(status_code=400, detail="Enter the 6-digit code from your email or verify your 4-digit PIN first.")
    ok, message = password_reset_mod.reset_password(body.email, body.code, body.new_password)
    if not ok:
        status = 422 if message.startswith("Weak password") else 400
        raise HTTPException(status_code=status, detail=message)
    if not auth_configured():
        # Honest stub: the code is burned and the password validated, but
        # no real account password can be written until Supabase is wired.
        return MessageResponse(detail=message + " (Note: real password storage is not wired yet — set Supabase keys; no account was changed by this test.)")
    return MessageResponse(detail=message)


@app.post("/api/user/pin", response_model=MessageResponse)
def set_user_pin(body: SetPinRequest, x_user_email: str | None = Header(default=None, alias="X-User-Email"), authorization: str | None = Header(default=None)) -> MessageResponse:
    """Set or change your own 4-digit recovery PIN (signed in). When a
    PIN already exists, the current PIN is required; first-time setup
    needs no current PIN."""
    email = _identity_email(x_user_email, authorization)
    try:
        new_pin = recovery_pin_mod.validate_pin(body.new_pin)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if recovery_pin_mod.has_pin(email):
        if not body.current_pin:
            raise HTTPException(status_code=422, detail="Enter your current 4-digit PIN to change it.")
        ok, _, _ = recovery_pin_mod.verify_pin(email, body.current_pin)
        if not ok:
            raise HTTPException(status_code=400, detail="Incorrect PIN, or no PIN is set for this email.")
    recovery_pin_mod.set_pin(email, new_pin)
    return MessageResponse(detail="Your 4-digit recovery PIN is set. You will need it to reset your password if you forget it.")


@app.post("/api/admin/pin-clear", response_model=MessageResponse)
def admin_clear_pin(body: PinClearRequest, request: Request) -> MessageResponse:
    """Admin: clear a user's PIN (e.g. they forgot it and email
    verification is off). The user then sets a new PIN in settings."""
    admin_email = require_admin(request)
    cleared = recovery_pin_mod.clear_pin(body.email)
    admin_audit_mod.log_admin_event("pin_cleared", f"Recovery PIN cleared for {body.email}." if cleared else f"PIN clear requested for {body.email} (no PIN was set).", admin_email)
    return MessageResponse(detail=f"PIN cleared for {body.email}." if cleared else f"No PIN was set for {body.email}.")


@app.post("/api/auth/send-verification", response_model=MessageResponse)
def send_verification(body: SendVerificationRequest) -> MessageResponse:
    if not auth_methods_mod.email_enabled():
        # Mail confirmation is OFF: no email is sent or needed.
        return MessageResponse(detail="Email verification is turned off — your account does not need email confirmation.")
    if not email_mod.smtp_configured():
        # Token is created + logged server-side only, never returned.
        email_mod.create_verification_token(body.email)
        logger.warning("SMTP not configured — verification requested for %s; token logged server-side only.", body.email)
        raise HTTPException(status_code=501, detail="Email sending is not configured — set SMTP_HOST, SMTP_USER and SMTP_PASSWORD in the backend environment.")
    try:
        sent, message = email_mod.send_verification(body.email)
    except Exception as e:  # noqa: BLE001 — surface SMTP failure honestly
        logger.exception("SMTP send failed for %s", body.email)
        raise HTTPException(status_code=502, detail=f"Could not send verification email: {e}") from e
    if not sent:
        raise HTTPException(status_code=501, detail=message)
    return MessageResponse(detail="Verification email sent. Check your inbox (and spam folder).")


@app.get("/api/auth/verify-email", response_model=MessageResponse)
def verify_email(token: str | None = None) -> MessageResponse:
    if not token:
        raise HTTPException(status_code=400, detail="Missing verification token.")
    email, message = email_mod.verify_token(token)
    if email is None:
        raise HTTPException(status_code=400, detail=message)
    # Verified now: mark the device binding verified, and pay any
    # pending referral reward (reward_on = signup_verified).
    devices_mod.mark_verified(email)
    reward = referrals_mod.reward_on_verification(email)
    if reward:
        # Bell for both sides of the referral reward.
        notifications_mod.notify_user(
            reward["referee_email"], "referral", "Referral reward credited",
            f"You earned {reward['referee_reward_credits']} credits and "
            f"{reward['referee_reward_minutes']} minutes for signing up with a referral.",
            "/dashboard/referrals")
        notifications_mod.notify_user(
            reward["referrer_email"], "referral", "Referral reward credited",
            f"Your referral signed up and verified: you earned "
            f"{reward['referrer_reward_credits']} credits and "
            f"{reward['referrer_reward_minutes']} minutes.",
            "/dashboard/referrals")
    detail = f"Email verified for {email}. You can now log in."
    if reward:
        detail += (
            f" Referral reward credited: you earned "
            f"{reward['referee_reward_credits']} credits and "
            f"{reward['referee_reward_minutes']} minutes; your referrer earned "
            f"{reward['referrer_reward_credits']} credits and "
            f"{reward['referrer_reward_minutes']} minutes."
        )
    return MessageResponse(detail=detail)


# --- Refer and Earn ---------------------------------------------------------



@app.get("/api/referrals/public")
def referrals_public() -> dict:
    """Public referral rewards (no sign-in): the register page shows
    the live numbers next to a ?ref=CODE link instead of hardcoding
    them. No user data, no codes — just the current admin settings."""
    s = referrals_mod.get_settings()
    return {
        "referrer_reward_credits": int(s["referrer_reward_credits"]),
        "referrer_reward_minutes": int(s["referrer_reward_minutes"]),
        "referee_reward_credits": int(s["referee_reward_credits"]),
        "referee_reward_minutes": int(s["referee_reward_minutes"]),
        "upgrade_bonus_credits": int(s["upgrade_bonus_credits"]),
        "max_referrals_per_user": int(s["max_referrals_per_user"]),
        "reward_on": s["reward_on"],
    }


@app.get("/api/referrals/me")
def referrals_me(
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    return referrals_mod.my_referrals(_identity_email(x_user_email, authorization))


def _released_device_owner(device_id: str) -> str | None:
    """Email of the account a device was most recently re-bound FROM
    (M5). devices.py releases a device bound to an *unverified*
    account to the next account that claims it, and keeps only the
    audit trail of that release ('rebind-unverified', detail
    'Previous unverified claim by <email> released.'). The current
    binding alone would never show the previous owner, so the
    referral same-device check reads it here. A later fresh bind or
    admin unbind supersedes the release (returns None); 'blocked'
    and 'unbind-requested' entries change no ownership and are
    skipped. Returns None when the device was never re-bound."""
    try:
        audit = devices_mod._load().get("audit") or []
    except Exception:  # noqa: BLE001 - an unreadable audit means "no previous owner"
        return None
    want = (device_id or "")[:16] + "…"
    prefix = "Previous unverified claim by "
    suffix = " released."
    for entry in reversed(audit):
        if (entry.get("device_id") or "") != want:
            continue
        event = entry.get("event")
        if event in ("blocked", "unbind-requested"):
            continue
        if event != "rebind-unverified":
            return None
        detail = entry.get("detail") or ""
        if detail.startswith(prefix) and detail.endswith(suffix):
            owner = detail[len(prefix):-len(suffix)].strip().lower()
            return owner or None
        return None
    return None


@app.post("/api/referrals/apply")
def referrals_apply(
    body: ReferralApplyRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    authorization: str | None = Header(default=None),
) -> dict:
    # The referee is always the signed-in caller — never an email from
    # the request body. The old body field let anyone attach their
    # code to somebody else's account.
    referee = _identity_email(x_user_email, authorization)
    device_id = body.device_id or x_device_id
    # Same-device check, same as register(): the device owner BEFORE
    # this referee claimed the device. The current binding alone
    # proves nothing here — by apply time the device is already
    # bound to the referee (a re-bind from an unverified referrer
    # released it to them), so the released claim from the device
    # audit is passed as previous_device_owner; without a release
    # the current owner is the previous owner.
    previous_device_owner = devices_mod.device_owner(device_id) if device_id else None
    released_owner = _released_device_owner(device_id) if device_id else None
    if released_owner:
        previous_device_owner = released_owner
    try:
        record = referrals_mod.apply_referral(body.code, referee, device_id,
                                              previous_device_owner=previous_device_owner)
    except ValueError as e:
        msg = str(e)
        if "cannot refer yourself" in msg or "same device" in msg:
            anticheat_mod.record_event(
                "referral_abuse", anticheat_mod.email_key(referee), msg[:200])
        raise HTTPException(status_code=422, detail=str(e)) from e
    if record.get("status") == "rewarded":
        settings = referrals_mod.get_settings()
        detail = (
            "Referral recorded — reward credited: you earned "
            f"{int(settings['referee_reward_credits'])} credits and "
            f"{int(settings['referee_reward_minutes'])} minutes; your referrer earned "
            f"{int(settings['referrer_reward_credits'])} credits and "
            f"{int(settings['referrer_reward_minutes'])} minutes.")
        # The reward paid right here (referee already confirmed), not
        # at a later verification — so the bells fire here too, with
        # the same wording verify_email uses. Without this, an
        # immediately-paid reward was silent for both sides.
        notifications_mod.notify_user(
            referee, "referral", "Referral reward credited",
            f"You earned {int(settings['referee_reward_credits'])} credits and "
            f"{int(settings['referee_reward_minutes'])} minutes for signing up with a referral.",
            "/dashboard/referrals")
        notifications_mod.notify_user(
            record["referrer_email"], "referral", "Referral reward credited",
            f"Your referral signed up and verified: you earned "
            f"{int(settings['referrer_reward_credits'])} credits and "
            f"{int(settings['referrer_reward_minutes'])} minutes.",
            "/dashboard/referrals")
    else:
        detail = "Referral recorded. The reward is credited after this email is verified."
    return {
        "detail": detail,
        "record": {**record, "referee_email": referrals_mod.mask_email(record["referee_email"])},
    }


@app.get("/api/admin/referrals")
def admin_referrals(request: Request) -> dict:
    require_admin(request)
    return referrals_mod.admin_overview()


@app.patch("/api/admin/referrals")
def admin_update_referrals(
    body: ReferralSettingsUpdate, request: Request
) -> dict:
    admin_email = require_admin(request)
    changed = body.model_dump(exclude_unset=True)
    result = referrals_mod.update_settings(changed)
    admin_audit_mod.log_admin_event("referral_settings_updated", f"Referral settings updated ({', '.join(f'{k}={v}' for k, v in changed.items())}).", admin_email)
    return result


@app.post("/api/admin/referrals/disable")
def admin_disable_referral(
    body: ReferralCodeAction, request: Request
) -> dict:
    admin_email = require_admin(request)
    if not referrals_mod.set_code_disabled(body.code, True):
        raise HTTPException(status_code=404, detail=f"Unknown referral code: {body.code}.")
    admin_audit_mod.log_admin_event("referral_code_disabled", f"Referral code {body.code.strip().upper()} disabled.", admin_email)
    return {"detail": f"Referral code {body.code.strip().upper()} disabled."}


@app.post("/api/admin/referrals/enable")
def admin_enable_referral(
    body: ReferralCodeAction, request: Request
) -> dict:
    admin_email = require_admin(request)
    if not referrals_mod.set_code_disabled(body.code, False):
        raise HTTPException(status_code=404, detail=f"Unknown referral code: {body.code}.")
    admin_audit_mod.log_admin_event("referral_code_enabled", f"Referral code {body.code.strip().upper()} enabled.", admin_email)
    return {"detail": f"Referral code {body.code.strip().upper()} enabled."}


@app.post("/api/admin/referrals/upgrade-bonus")
def admin_upgrade_bonus(
    body: UpgradeBonusRequest, request: Request
) -> dict:
    """Pay the upgrade bonus manually (test hook). In Phase 6 the
    payment webhook calls the same apply_upgrade_bonus() function."""
    admin_email = require_admin(request)
    paid = referrals_mod.apply_upgrade_bonus(body.referee_email, actor=admin_email)
    if paid is None:
        raise HTTPException(status_code=422, detail="No upgrade bonus to pay for this user (no rewarded referral, or the bonus is 0 / already paid).")
    notifications_mod.notify_user(
        paid["referrer_email"], "referral", "Referral upgrade bonus paid",
        f"Your referred user upgraded to a paid plan: you earned a bonus of "
        f"{paid['bonus_credits']} credits.", "/dashboard/referrals")
    return {"detail": f"Upgrade bonus of {paid['bonus_credits']} credits paid to {paid['referrer_email']}."}


# --- Single device, single account ------------------------------------------

@app.post("/api/devices/check")
def device_check(
    body: DeviceCheckRequest,
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    user_agent: str | None = Header(default=None, alias="User-Agent"),
) -> dict:
    allowed, message = devices_mod.check_device(x_device_id, body.email, user_agent)
    if not allowed:
        raise HTTPException(status_code=403, detail=message)
    return {"allowed": True, "detail": message, "device_id": x_device_id}


@app.get("/api/devices/me")
def devices_me(
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    return devices_mod.my_devices(_identity_email(x_user_email, authorization))


@app.post("/api/devices/request-unbind")
def devices_request_unbind(
    body: DeviceUnbindRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    email = _identity_email(x_user_email, authorization)
    try:
        req = devices_mod.request_unbind(email, body.device_id, body.reason)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"detail": "Unbind request sent to the admin. Your device stays linked until the admin approves it.", "request": req}


@app.get("/api/admin/devices")
def admin_devices(request: Request) -> dict:
    require_admin(request)
    return devices_mod.admin_overview()


@app.post("/api/admin/devices/{user_id}/unbind")
def admin_unbind_device(
    user_id: str, request: Request
) -> dict:
    require_admin(request)
    try:
        result = devices_mod.admin_unbind(user_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"detail": f"Unbound {len(result['unbound_devices'])} device(s) for {result['user_email']}.", **result}


@app.get("/api/admin/smtp")
def admin_get_smtp(request: Request) -> dict:
    require_admin(request)
    return email_mod.smtp_settings()  # never includes the password


@app.patch("/api/admin/smtp")
def admin_update_smtp(body: SmtpSettingsUpdate, request: Request) -> dict:
    admin_email = require_admin(request)
    result = email_mod.update_smtp_settings(body.smtp_host, body.smtp_port, body.smtp_from, body.smtp_use_tls, body.smtp_user, body.smtp_password)
    changed = [name for name, val in (("host", body.smtp_host), ("port", body.smtp_port), ("from", body.smtp_from), ("use_tls", body.smtp_use_tls), ("user", body.smtp_user)) if val is not None]
    if body.smtp_password:
        changed.append("password replaced")
    # Password value never logged.
    admin_audit_mod.log_admin_event("smtp_updated", f"SMTP settings updated ({', '.join(changed) or 'nothing'}).", admin_email)
    return result


# --- Rate limits: admin-configurable, whole API (see rate_limits.py) -----

@app.get("/api/admin/rate-limits")
def admin_get_rate_limits(request: Request) -> dict:
    """Every rule with its limit / window / lock / enabled flag and the
    per-plan general limits. Changes take effect on the next request."""
    require_admin(request)
    return rate_limits_mod.public_config(rate_limits_mod.load_config())


@app.patch("/api/admin/rate-limits")
def admin_update_rate_limits(
    body: RateLimitsUpdate, request: Request
) -> dict:
    """Change limits, windows, locks or enable/disable per rule, e.g.
    {"rules": {"login": {"limit": 3}}} or
    {"rules": {"general": {"per_plan": {"creator": 150}}}}.
    Unknown rule / plan / non-positive limit -> 422."""
    admin_email = require_admin(request)
    try:
        config = rate_limits_mod.update_rules(body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    logger.info("Admin updated rate limits")
    admin_audit_mod.log_admin_event("rate_limits_updated", f"Rate limits updated ({', '.join(sorted((body.rules or {}).keys())) or 'no rules'}).", admin_email)
    return rate_limits_mod.public_config(config)


@app.post("/api/admin/rate-limits/reset")
def admin_reset_rate_limits(request: Request) -> dict:
    """Clear every in-memory counter + lock (ops/test hook). Saved
    limits are untouched — only the live buckets reset."""
    admin_email = require_admin(request)
    result = rate_limits_mod.reset_buckets()
    admin_audit_mod.log_admin_event("rate_limits_reset", "All rate-limit counters + locks cleared (saved limits untouched).", admin_email)
    return result


# --- Maintenance mode: admin switch + auto-update hooks (see maintenance.py) ---

@app.get("/api/maintenance/status")
def maintenance_status() -> dict:
    """Public: is the app in maintenance, and what message to show.
    Never blocked by maintenance itself (the frontend reads this to
    decide whether to show the maintenance page)."""
    return maintenance_mod.public_status()


@app.get("/api/admin/maintenance", response_model=MaintenanceSettings)
def admin_get_maintenance(request: Request) -> MaintenanceSettings:
    """Full state, including the auto-disable deadline."""
    require_admin(request)
    return maintenance_mod.load_state()


@app.patch("/api/admin/maintenance", response_model=MaintenanceSettings)
def admin_update_maintenance(
    body: MaintenanceUpdate, request: Request
) -> MaintenanceSettings:
    """Turn maintenance ON/OFF, change the message, allowed IPs or
    retry time. Enabling (re)arms the 30-minute safety timeout, so a
    crashed update can never leave the app stuck in maintenance."""
    admin_email = require_admin(request)
    result = maintenance_mod.update_state(body)
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("maintenance_updated", f"Maintenance updated ({changed}).", admin_email)
    return result


@app.post("/api/admin/maintenance/begin-update", response_model=MaintenanceSettings)
def admin_begin_update(request: Request) -> MaintenanceSettings:
    """Auto-update hook, step 1: maintenance ON (with the update
    message + 30-minute safety timeout) BEFORE any code is touched."""
    admin_email = require_admin(request)
    logger.info("Maintenance ON for automated update")
    result = maintenance_mod.begin_update()
    admin_audit_mod.log_admin_event("maintenance_update_begun", "Maintenance ON for automated update (30-minute safety timeout armed).", admin_email)
    return result


@app.post("/api/admin/maintenance/end-update", response_model=MaintenanceSettings)
def admin_end_update(request: Request) -> MaintenanceSettings:
    """Auto-update hook, step 2: maintenance OFF after a successful
    deploy + health check. The app is back to normal."""
    admin_email = require_admin(request)
    logger.info("Maintenance OFF — update complete")
    result = maintenance_mod.end_update()
    admin_audit_mod.log_admin_event("maintenance_update_ended", "Maintenance OFF — update complete.", admin_email)
    return result


# --- Out-of-band webhook alerts (see alerts.py) --------------------------

@app.get("/api/admin/alerts")
def admin_get_alerts(request: Request) -> dict:
    """Admin-only: whether a webhook URL is configured, whether
    alerts are switched on, and a host-only hint of the receiver.
    The URL itself is never returned."""
    require_admin(request)
    return alerts_mod.status()


@app.patch("/api/admin/alerts")
def admin_update_alerts(body: alerts_mod.AlertsUpdate, request: Request) -> dict:
    """Admin-only: save the webhook URL and/or flip the on/off
    switch. An empty webhook_url clears the stored URL. The URL is
    stored in a 0600 file and never returned or logged."""
    admin_email = require_admin(request)
    if body.webhook_url is None and body.enabled is None:
        raise HTTPException(status_code=422, detail="Provide webhook_url or enabled.")
    try:
        if body.webhook_url is not None:
            if body.webhook_url.strip() == "":
                alerts_mod.clear_webhook_url()
            else:
                alerts_mod.set_webhook_url(body.webhook_url)
        if body.enabled is not None:
            alerts_mod.set_enabled(body.enabled)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    parts = []
    if body.webhook_url is not None:
        parts.append("webhook URL cleared" if body.webhook_url.strip() == "" else "webhook URL saved")
    if body.enabled is not None:
        parts.append(f"switch {'on' if body.enabled else 'off'}")
    # The URL value is never logged.
    admin_audit_mod.log_admin_event("alerts_updated", f"Webhook alert settings saved ({'; '.join(parts)}).", admin_email)
    return {"detail": "Webhook alert settings saved.", **alerts_mod.status()}


@app.post("/api/admin/alerts/test")
def admin_test_alerts(request: Request) -> dict:
    """Admin-only: send ONE test ping to the configured webhook URL
    and report the honest delivery status (delivered / failed +
    HTTP status). 409 when no URL is configured or alerts are off."""
    require_admin(request)
    try:
        result = alerts_mod.send_test()
    except alerts_mod.AlertsNotConfigured as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return result


@app.get("/api/user/me")
def me(authorization: str | None = Header(default=None)) -> dict:
    """The real Supabase user behind the Bearer token. The token is
    verified by asking Supabase itself (GET /auth/v1/user)."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header.")
    if not auth_configured():
        raise _not_configured()
    try:
        user = supabase_auth_mod.get_user(authorization[len("Bearer "):].strip())
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"id": user["id"], "email": user["email"], "name": user.get("name")}


# --- Admin-managed custom pages (see pages.py) ---------------------------

@app.get("/api/pages")
def list_public_pages() -> dict:
    """Visible custom pages (slug + title) for the footer."""
    return {"pages": pages_mod.list_public_pages()}


@app.get("/api/pages/{slug}")
def get_public_page(slug: str) -> dict:
    """One visible custom page. 404 when unknown or hidden."""
    page = pages_mod.get_page(slug)
    if page is None or not page.get("visible", True):
        raise HTTPException(status_code=404, detail=f"No page: {slug}.")
    return page


@app.get("/api/admin/pages")
def admin_list_pages(request: Request) -> dict:
    """Every custom page, including hidden ones (admin only)."""
    require_admin(request)
    return {"pages": pages_mod.list_pages()}


@app.post("/api/admin/pages", status_code=201)
def admin_create_page(body: pages_mod.CustomPageCreate, request: Request) -> dict:
    """Create a custom page. Duplicate slug -> 409, bad slug/title/
    content or a reserved slug -> 422."""
    admin_email = require_admin(request)
    try:
        page = pages_mod.create_page(body.slug, body.title, body.content, body.visible)
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("page_created", f"Custom page '{body.slug}' created (visible={body.visible}).", admin_email)
    return page


@app.patch("/api/admin/pages/{slug}")
def admin_update_page(slug: str, body: pages_mod.CustomPageUpdate, request: Request) -> dict:
    """Edit a custom page (title, content and/or visibility)."""
    admin_email = require_admin(request)
    try:
        page = pages_mod.update_page(slug, body.title, body.content, body.visible)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("page_updated", f"Custom page '{slug}' updated.", admin_email)
    return page


@app.delete("/api/admin/pages/{slug}")
def admin_delete_page(slug: str, request: Request) -> dict:
    admin_email = require_admin(request)
    try:
        pages_mod.delete_page(slug)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    admin_audit_mod.log_admin_event("page_deleted", f"Custom page '{slug}' deleted.", admin_email)
    return {"detail": f"Page '{slug}' deleted."}


# --- Anti-cheat (see anticheat.py) ---------------------------------------
# Scores are heuristics for human review, never verdicts. The admin
# summary says so on the page itself; blocks are temporary (1 hour)
# and reversible from the admin panel.

@app.get("/api/admin/anticheat")
def admin_anticheat_summary(request: Request) -> dict:
    """Totals, flagged identities, active blocks, recent events."""
    require_admin(request)
    return anticheat_mod.admin_summary()


@app.get("/api/admin/anticheat/events")
def admin_anticheat_events(request: Request, limit: int = 50) -> dict:
    """Anti-cheat event log, newest first (default 50, max 200)."""
    require_admin(request)
    return {"events": anticheat_mod.list_events(limit)}


@app.post("/api/admin/anticheat/unblock")
def admin_anticheat_unblock(body: anticheat_mod.UnblockRequest, request: Request) -> dict:
    """Lift a temporary auto-block. The score and flags stay as
    history — only the block itself is cleared."""
    admin_email = require_admin(request)
    if not anticheat_mod.unblock(body.identity):
        raise HTTPException(status_code=404, detail=f"No anti-cheat record for '{body.identity}'.")
    admin_audit_mod.log_admin_event("anticheat_unblocked", f"Anti-cheat block lifted for {body.identity} (score/flags kept as history).", admin_email)
    return {"detail": f"Unblocked {body.identity}."}


@app.get("/api/admin/anticheat/settings")
def admin_anticheat_settings(request: Request) -> dict:
    """The auto-ban threshold: how many temporary blocks an email
    identity gets before it auto-bans (default 3)."""
    require_admin(request)
    return {"auto_ban_after_blocks": anticheat_mod.get_auto_ban_threshold(),
            "min": anticheat_mod.MIN_AUTO_BAN_AFTER_BLOCKS,
            "max": anticheat_mod.MAX_AUTO_BAN_AFTER_BLOCKS}


@app.put("/api/admin/anticheat/settings")
def admin_anticheat_update_settings(body: AutoBanSettingsUpdate, request: Request) -> dict:
    """Set the auto-ban threshold (1–10; anything else is a 422 from
    the model). Audit-logged. Takes effect immediately for the next
    temporary block — blocks already counted are not re-scored."""
    admin_email = require_admin(request)
    try:
        value = anticheat_mod.set_auto_ban_threshold(body.auto_ban_after_blocks)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("anticheat_auto_ban_threshold", f"Auto-ban threshold set to {value} temporary blocks.", admin_email)
    return {"auto_ban_after_blocks": value}


# --- Phase 6: credits, subscriptions, payments, flags, versions ---------
# SERVER-ONLY: every balance, price and plan here comes from the
# server's own files (plans.json, credits ledger, subscriptions).
# The client sends only choices (which plan, which gateway) — never
# amounts, balances or plan slugs that decide anything.

@app.get("/api/billing/credits")
def my_credits(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's credit balance (server-side)."""
    return credits_mod.get_balance(user_email)


@app.get("/api/billing/subscription")
def my_subscription(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's plan + billing period (server-side)."""
    sub = subscriptions_mod.get_subscription(user_email)
    plan = subscriptions_mod.effective_plan(user_email)
    return {
        "email": user_email,
        "plan_slug": sub["plan_slug"],
        "plan_name": plan.name,
        "billing": sub["billing"],
        "period_start": sub["period_start"],
        "period_end": sub["period_end"],
        "is_active": sub.get("status") == "active",
        # The gateway of the last purchase — the profile page reads
        # it to say honestly whether auto-pay is available on it.
        "gateway": sub.get("gateway"),
    }


# --- Razorpay Subscriptions billing (razorpay_billing.py) ----------------
# The gateway is the source of truth for recurring charges: the
# subscribe endpoint creates a REAL Razorpay Subscription (TEST
# mode only) and the plan is granted only by a signature-verified
# webhook. POST /api/billing/verify only confirms the checkout —
# it never grants a plan. See RAZORPAY_BILLING.md.

class SubscribeBody(BaseModel):
    plan_id: str
    period: str = "monthly"


@app.get("/api/billing/topup-packs")
def list_topup_packs() -> list[dict]:
    """The top-up packs (price, minutes, validity) from the server
    store — never hardcoded. Public: the Upgrade page shows the pack
    price in the user's currency."""
    from . import topup_packs as topup_packs_mod
    return [p.model_dump() for p in topup_packs_mod.load_packs() if p.is_active]


@app.get("/api/billing/me")
def billing_me(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's billing view: current plan, subscription
    status, next billing date, payment history and warnings."""
    return razorpay_mod.get_billing_me(user_email)


@app.post("/api/billing/subscribe")
def billing_subscribe(body: SubscribeBody, user_email: str = Depends(_identity_email)) -> dict:
    """Create a Razorpay Subscription (monthly/yearly) for a plan.
    The billing currency is resolved server-side from the user's
    locked country (INR for India, USD otherwise) — the client
    never chooses it. Returns the subscription id + the public key
    id for Razorpay Checkout. The plan is NOT granted here — only
    the webhook grants it. Raises 422 for a bad plan/period or an
    existing active subscription; 503 when Razorpay is not configured."""
    currency = str(country_mod.resolve_currency(email=user_email).get("currency") or "INR").upper()
    if currency not in ("INR", "USD"):
        currency = "INR"
    try:
        return razorpay_mod.create_subscription(user_email, body.plan_id, body.period, currency)
    except razorpay_mod.NotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


class VerifyCheckoutBody(BaseModel):
    razorpay_payment_id: str
    razorpay_subscription_id: str
    razorpay_signature: str


@app.post("/api/billing/verify")
def billing_verify(body: VerifyCheckoutBody, user_email: str = Depends(_identity_email)) -> dict:
    """Confirm a Razorpay Checkout payment (HMAC-SHA256 of
    "payment_id|subscription_id", constant-time). This only
    confirms the checkout — the plan is granted by the webhook.
    The subscription must belong to the signed-in user."""
    sub = razorpay_mod._find_sub_by_rzp_id(
        razorpay_mod._load_subs()["subscriptions"], body.razorpay_subscription_id)
    if sub is None or sub.get("user_id") != user_email:
        raise HTTPException(status_code=403, detail="That subscription does not belong to you.")
    if not razorpay_mod.verify_checkout_signature(
            body.razorpay_payment_id, body.razorpay_subscription_id, body.razorpay_signature):
        raise HTTPException(status_code=401, detail="Bad checkout signature.")
    return {"ok": True, "detail": "Payment received, activating",
            "razorpay_subscription_id": body.razorpay_subscription_id}


@app.post("/api/billing/cancel")
def billing_cancel(user_email: str = Depends(_identity_email)) -> dict:
    """Cancel auto-renew at the end of the current cycle. The plan
    stays active until the period ends, then moves to Free."""
    try:
        return razorpay_mod.cancel(user_email)
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


class ChangePlanBody(BaseModel):
    plan_id: str
    period: str = "monthly"


@app.post("/api/billing/change-plan")
def billing_change_plan(body: ChangePlanBody, user_email: str = Depends(_identity_email)) -> dict:
    """Change plan: an upgrade (higher monthly price) applies now;
    a downgrade applies at the cycle end."""
    try:
        return razorpay_mod.change_plan(user_email, body.plan_id, body.period)
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


class TopupBody(BaseModel):
    pack_id: str = "topup-60"


@app.post("/api/billing/topup")
def billing_topup(body: TopupBody, user_email: str = Depends(_identity_email)) -> dict:
    """Create a Razorpay Order for a top-up pack. Paid plans only.
    The minutes are added only after the payment.captured webhook."""
    try:
        return razorpay_mod.create_topup(user_email, body.pack_id)
    except razorpay_mod.NotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


class VerifyTopupBody(BaseModel):
    razorpay_payment_id: str
    razorpay_order_id: str
    razorpay_signature: str


@app.post("/api/billing/topup/verify")
def billing_topup_verify(body: VerifyTopupBody, user_email: str = Depends(_identity_email)) -> dict:
    """Confirm a top-up checkout (HMAC-SHA256 of
    "payment_id|order_id"). Records the payment as verified — the
    minutes are added by the payment.captured webhook, never here."""
    if not razorpay_mod.verify_topup_signature(
            body.razorpay_payment_id, body.razorpay_order_id, body.razorpay_signature):
        raise HTTPException(status_code=401, detail="Bad checkout signature.")
    try:
        return razorpay_mod.confirm_topup_payment(
            user_email, body.razorpay_payment_id, body.razorpay_order_id)
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


# --- Top-ups (Task 3): extra minutes -------------------------------------
# The Task 3 surface. The older /api/billing/topup endpoints still
# work unchanged; these are the fixed paths the frontend builds
# to. Packs are priced in the user's currency; eligibility is
# enforced server-side; minutes are granted only by the webhook.

class TopupOrderBody(BaseModel):
    pack_id: str


class TopupVerifyBody(BaseModel):
    razorpay_payment_id: str
    razorpay_order_id: str
    razorpay_signature: str


@app.get("/api/topups/packs")
def list_topup_packs_v3(user_email: str = Depends(_identity_email)) -> dict:
    """The top-up packs in the user's currency, with the eligible
    flag the frontend builds the buy button from:
    {eligible, reason, currency, packs: [{id, name, minutes,
    price_minor, validity_days, is_active, sort_order}]}. Free
    users get eligible=false (TOPUP_NOT_ALLOWED); USD users get
    eligible=false, reason 'coming_soon', packs [] until USD is
    live. validity_days is always 180 — minutes expire 6 months
    after purchase, never from first use."""
    return topups_mod.public_packs(user_email)


@app.post("/api/topups/order")
def create_topup_order(body: TopupOrderBody, user_email: str = Depends(_identity_email)) -> dict:
    """Create a Razorpay Order for a top-up pack (TEST mode only).
    Eligibility is re-checked server-side. Returns {order_id,
    razorpay_order_id, amount_minor, currency, key_id}. The
    minutes are added only after the payment.captured / order.paid
    webhook — never here."""
    try:
        result = razorpay_mod.create_topup(user_email, body.pack_id)
    except razorpay_mod.NotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except razorpay_mod.RazorpayError as e:
        message = str(e)
        if message.startswith("TOPUP_NOT_ALLOWED"):
            raise HTTPException(status_code=422, detail={
                "code": "TOPUP_NOT_ALLOWED",
                "message": topups_mod.TOPUP_NOT_ALLOWED_MSG,
                "action": "upgrade"}) from e
        raise HTTPException(status_code=422, detail=message) from e
    return {"order_id": result["order_id"],
            "razorpay_order_id": result["razorpay_order_id"],
            "amount_minor": result["amount_minor"],
            "currency": result["currency"],
            "key_id": result["key_id"]}


@app.post("/api/topups/verify")
def verify_topup_order(body: TopupVerifyBody, user_email: str = Depends(_identity_email)) -> dict:
    """Confirm a top-up checkout (HMAC-SHA256 of
    "order_id|payment_id" with the key secret, constant-time —
    Razorpay's real Checkout signature order). This only confirms
    the checkout — the minutes are added by the payment.captured /
    order.paid webhook, never here."""
    if not topups_mod.verify_order_signature(
            body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature):
        raise HTTPException(status_code=401, detail="Bad checkout signature.")
    try:
        result = razorpay_mod.confirm_topup_payment(
            user_email, body.razorpay_payment_id, body.razorpay_order_id)
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {**result, "detail": "Payment received, adding minutes"}


@app.post("/api/webhooks/razorpay")
async def razorpay_webhook(request: Request) -> dict:
    """THE Razorpay webhook URL to paste in the Razorpay dashboard:
    POST {APP_URL}/api/webhooks/razorpay. Reads the RAW body,
    verifies X-Razorpay-Signature (HMAC-SHA256 with the webhook
    secret), rejects on mismatch (401), and processes the event
    idempotently by X-Razorpay-Event-Id. Subscription events are
    handled here; one-time order events fall through to the same
    verification the payments webhook uses (they arrive on this
    URL too when the dashboard is configured with it). Returns 200
    quickly; errors are logged without secrets."""
    raw = await request.body()
    headers = dict(request.headers)
    try:
        return razorpay_mod.handle_webhook(raw, headers)
    except razorpay_mod.PaymentError as e:
        raise HTTPException(status_code=401, detail=str(e)) from e
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/razorpay/status")
def admin_razorpay_status(request: Request) -> dict:
    """Razorpay configuration state (configured / not-configured
    only — never a key value)."""
    require_admin(request)
    return razorpay_mod.status()


@app.post("/api/admin/razorpay/sync-plans")
def admin_razorpay_sync_plans(request: Request) -> dict:
    """Create Razorpay Plans for every fixed-price plan + period
    that does not have one yet (or whose price changed — a new
    Razorpay plan is created, never an edit). Audit-logged."""
    admin_email = require_admin(request)
    try:
        result = razorpay_mod.sync_plans()
    except razorpay_mod.NotConfigured as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "razorpay_sync", f"Synced {len(result['synced'])} Razorpay plan(s).", admin_email)
    return result


@app.get("/api/admin/razorpay/webhooks")
def admin_razorpay_webhooks(request: Request) -> list[dict]:
    """The webhook log (most recent first) — every delivery, its
    status, and whether it was a duplicate."""
    require_admin(request)
    return razorpay_mod.list_webhook_events()


@app.post("/api/admin/razorpay/webhooks/{event_id}/replay")
def admin_razorpay_replay(event_id: str, request: Request) -> dict:
    """Re-process a recorded webhook event. Safe: the handler is
    idempotent by event id AND by period/order key, so replaying
    can never double-grant. Audit-logged."""
    admin_email = require_admin(request)
    try:
        result = razorpay_mod.replay_webhook_event(event_id)
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "razorpay_webhook_replayed", f"Replayed webhook event {event_id}.", admin_email)
    return result


@app.get("/api/admin/payments")
def admin_payments_overview(request: Request) -> dict:
    """Payments, refunds, failed payments, subscriptions and a plan
    breakdown (admin only)."""
    require_admin(request)
    return razorpay_mod.admin_payments_overview()


@app.post("/api/admin/razorpay/run-downgrades")
def admin_run_downgrades(request: Request) -> dict:
    """Run the downgrade job now (admin only): users whose period
    ended with no successful renewal move to Free; pending
    downgrades apply at the cycle end."""
    admin_email = require_admin(request)
    result = razorpay_mod.run_downgrade_job()
    admin_audit_mod.log_admin_event(
        "razorpay_downgrades_run",
        f"Downgraded {len(result['downgraded'])} to Free, {len(result['past_due'])} past due, "
        f"{len(result['applied_pending'])} pending changes applied.",
        admin_email)
    return {"ok": True, **result}


@app.get("/api/me/storage")
def my_storage(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's storage usage against their plan limit
    (server-side, real on-disk bytes — see storage_usage). The
    dashboard meter reads this; the frontend never computes usage
    or a limit itself."""
    plan = _effective_plan(user_email)
    return storage_usage_mod.compute_usage(user_email, plan)


# --- Daily/weekly usage limits + fair-use safety limits (2026-11-23) -----
# See usage_limits.py. The hidden clip cap and every safety value
# are admin-only: they never appear in GET /api/usage, GET
# /api/plans, or any other public response.

class UserSettingsUpdate(BaseModel):
    timezone: str | None = None


class UserLimitOverridesUpdate(BaseModel):
    # Minute overrides accept fractions (a 30s video is 0.5 min);
    # clip/count overrides are whole numbers. Weekly-only: there is
    # no daily_minutes override (the daily limit was removed).
    weekly_minutes: float | None = None
    hidden_max_clips_per_project: int | None = None
    safety_max_clips_per_project: int | None = None
    safety_max_clips_per_day: int | None = None
    safety_max_concurrent_jobs: int | None = None
    safety_max_rerenders_per_clip_per_day: int | None = None
    safety_max_render_seconds_per_day: int | None = None
    reason: str | None = None


class TopupGrantRequest(BaseModel):
    minutes: float = Field(..., gt=0)
    expires_at: int = Field(..., gt=0)
    reason: str = ""


class AdminTopupPackCreate(BaseModel):
    id: str | None = None
    name: str
    minutes: int = Field(..., gt=0)
    price_inr_paise: int = Field(..., ge=0)
    price_usd_cents: int = Field(..., ge=0)
    validity_days: int = Field(180, ge=1)
    is_active: bool = True
    sort_order: int = 0


class AdminTopupPackUpdate(BaseModel):
    name: str | None = None
    minutes: int | None = Field(default=None, gt=0)
    price_inr_paise: int | None = Field(default=None, ge=0)
    price_usd_cents: int | None = Field(default=None, ge=0)
    validity_days: int | None = Field(default=None, ge=1)
    is_active: bool | None = None
    sort_order: int | None = None


class AdminGrantMinutesBody(BaseModel):
    minutes: float = Field(..., gt=0)
    source: str = "promo"
    expiry_days: int = Field(90, ge=0)
    reason: str = ""


class AdminRevokeMinutesBody(BaseModel):
    bucket_id: str
    reason: str = ""


class AdminAllowTopupBody(BaseModel):
    allow: bool
    reason: str = ""


class AdminTopupRefundBody(BaseModel):
    order_id: str | None = None
    bucket_id: str | None = None
    reason: str = ""


class AdminTopupSettingsBody(BaseModel):
    refund_window_days: int | None = Field(default=None, ge=0)
    usd_enabled: bool | None = None


class AbuseFlagActionRequest(BaseModel):
    action: str
    note: str = ""


@app.get("/api/usage")
def my_usage(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's weekly usage against their plan limit,
    in their own timezone: {timezone, weekly {used, limit,
    resets_at}, topup_minutes, extra_minutes, buckets [{id, source,
    minutes_total, minutes_remaining, expires_at, pack_id}],
    storage {used_bytes, limit_bytes}}. The weekly window is 7
    days from the user's billing date (never Monday). The hidden
    clip cap and safety limits never appear here."""
    return usage_limits_mod.get_usage(user_email)


@app.get("/api/me/settings")
def my_settings(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's settings (today: timezone only)."""
    return {"timezone": usage_limits_mod.get_timezone(user_email)}


@app.put("/api/me/settings")
def update_my_settings(body: UserSettingsUpdate, user_email: str = Depends(_identity_email)) -> dict:
    """Set the user's timezone (used for the weekly window).
    An unknown timezone is a 422; omitted fields are left alone."""
    if body.timezone is None:
        return {"timezone": usage_limits_mod.get_timezone(user_email)}
    try:
        return usage_limits_mod.set_timezone(user_email, body.timezone)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/usage/report")
def admin_usage_report(request: Request, user_id: str | None = None, week: str | None = None, date: str | None = None) -> dict:
    """Admin usage report: one row per (user, billing-anchored
    week) — {rows: [{user_id, week_start, minutes_used, jobs,
    topup_used}]}. Optional ?user_id=, ?week= (YYYY-MM-DD week
    start) and ?date= (YYYY-MM-DD, the week containing that date)
    filters."""
    require_admin(request)
    return usage_limits_mod.usage_report(user_id=user_id, week=week, date=date)


@app.get("/api/admin/users/{user_id}/overrides")
def admin_get_user_overrides(user_id: str, request: Request) -> dict:
    """Admin: the per-user limit overrides for a user (weekly,
    hidden clip cap, all five safety fields) plus the stored reason
    and who set them. Empty when none are set."""
    require_admin(request)
    return {"overrides": usage_limits_mod.get_overrides(user_id)}


@app.put("/api/admin/users/{user_id}/overrides")
def admin_set_user_overrides(user_id: str, body: UserLimitOverridesUpdate, request: Request) -> dict:
    """Admin: set per-user limit overrides (weekly, hidden clip
    cap, all five safety fields). reason is REQUIRED — an override
    without one is a 422. Audit-logged."""
    admin_email = require_admin(request)
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail="An override needs a reason.")
    fields = body.model_dump(exclude_unset=True)
    fields.pop("reason", None)
    if not fields:
        raise HTTPException(status_code=422, detail="No override fields given.")
    try:
        overrides = usage_limits_mod.set_overrides(user_id, fields, reason, admin_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    changed = ", ".join(sorted(fields))
    admin_audit_mod.log_admin_event(
        "user_limit_overrides_set",
        f"Limit overrides for {user_id} set ({changed}); reason: {reason}.", admin_email)
    return {"overrides": overrides}


@app.post("/api/admin/users/{user_id}/topup")
def admin_grant_user_topup(user_id: str, body: TopupGrantRequest, request: Request) -> dict:
    """Admin: grant top-up minutes to a user (consumable pool,
    expires at expires_at, epoch seconds). Audit-logged."""
    admin_email = require_admin(request)
    try:
        result = usage_limits_mod.grant_topup(user_id, body.minutes, body.expires_at, body.reason)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "user_topup_granted",
        f"Granted {body.minutes} top-up minutes to {user_id} (expires {body.expires_at}).",
        admin_email)
    return result


# --- Top-ups (Task 3): admin ---------------------------------------------

@app.get("/api/admin/topups/packs")
def admin_list_topup_packs(request: Request) -> list[dict]:
    """Admin: all top-up packs (including inactive)."""
    require_admin(request)
    return topups_mod.list_packs_admin()


@app.post("/api/admin/topups/packs")
def admin_create_topup_pack(body: AdminTopupPackCreate, request: Request) -> dict:
    """Admin: create a top-up pack. Audit-logged."""
    admin_email = require_admin(request)
    try:
        return topups_mod.create_pack(body.model_dump(), admin_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.patch("/api/admin/topups/packs/{pack_id}")
def admin_update_topup_pack(pack_id: str, body: AdminTopupPackUpdate, request: Request) -> dict:
    """Admin: edit a top-up pack (name, minutes, prices, validity,
    active, sort order). Audit-logged."""
    admin_email = require_admin(request)
    try:
        return topups_mod.update_pack(pack_id, body.model_dump(exclude_unset=True), admin_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/users/{user_id}/buckets")
def admin_user_buckets(user_id: str, request: Request) -> dict:
    """Admin: one user's minute buckets (all sources, including
    expired/revoked) — {buckets: [{id, source, minutes_total,
    minutes_remaining, expires_at, pack_id}]}."""
    require_admin(request)
    return {"buckets": topups_mod.list_buckets(user_id, include_expired=True)}


@app.post("/api/admin/users/{user_id}/grant-minutes")
def admin_grant_minutes(user_id: str, body: AdminGrantMinutesBody, request: Request) -> dict:
    """Admin: grant bonus minutes (promo or compensation) with a
    reason and expiry. Each grant is audited and shown to the user
    as 'Bonus minutes'. Bonus minutes are never refundable."""
    admin_email = require_admin(request)
    if not (body.reason or "").strip():
        raise HTTPException(status_code=422, detail="A grant needs a reason.")
    try:
        return topups_mod.grant_admin_minutes(
            user_id, body.minutes, body.source, body.expiry_days, body.reason, admin_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/admin/users/{user_id}/revoke-minutes")
def admin_revoke_minutes(user_id: str, body: AdminRevokeMinutesBody, request: Request) -> dict:
    """Admin: revoke a bucket (remaining minutes go to 0).
    Audit-logged."""
    admin_email = require_admin(request)
    owned = any(b.get("id") == body.bucket_id
                for b in topups_mod.list_buckets(user_id, include_expired=True))
    if not owned:
        raise HTTPException(status_code=422, detail="That bucket does not belong to this user.")
    try:
        return topups_mod.revoke_bucket(body.bucket_id, body.reason or "", admin_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/admin/users/{user_id}/allow-topup")
def admin_allow_topup(user_id: str, body: AdminAllowTopupBody, request: Request) -> dict:
    """Admin: allow (or disallow) top-up purchases for a user
    without a paid plan (the Business path). Audit-logged."""
    admin_email = require_admin(request)
    return topups_mod.set_allow_topup(user_id, body.allow, admin_email, body.reason or "")


@app.post("/api/admin/topups/refund")
def admin_topup_refund(body: AdminTopupRefundBody, request: Request) -> dict:
    """Admin: refund a top-up order (by order_id or bucket_id).
    Refundable only when none of the pack's minutes were used and
    the request is within the refund window (default 7 days).
    Creates the Razorpay refund, zeroes the bucket, audit-logs it.
    503 when Razorpay is not configured (no refund can be made)."""
    admin_email = require_admin(request)
    try:
        order, bucket, payment_id = topups_mod.prepare_refund(body.order_id, body.bucket_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not payment_id:
        raise HTTPException(status_code=422, detail="No Razorpay payment is recorded for this order.")
    if not razorpay_mod.is_configured():
        raise HTTPException(status_code=503, detail="Razorpay is not configured — the refund cannot be made.")
    try:
        razorpay_mod.refund_payment(payment_id)
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return topups_mod.apply_refund(order, bucket, body.reason or "", admin_email)


@app.get("/api/admin/topups/report")
def admin_topup_report(request: Request) -> dict:
    """Admin: top-up report — {revenue (minor units by currency),
    minutes_sold, minutes_used, minutes_expired, per_pack,
    bonus_granted}."""
    require_admin(request)
    return topups_mod.topup_report()


@app.post("/api/admin/topups/expire")
def admin_topup_expire(request: Request) -> dict:
    """Admin: run the bucket expiry job now (the nightly job):
    mark past-expiry buckets expired and warn users 7 days and 1
    day before a bucket with minutes expires."""
    require_admin(request)
    return topups_mod.expire_buckets()


@app.get("/api/admin/topups/settings")
def admin_topup_settings(request: Request) -> dict:
    """Admin: top-up settings (refund window, USD live)."""
    require_admin(request)
    return topups_mod.get_settings()


@app.post("/api/admin/topups/settings")
def admin_update_topup_settings(body: AdminTopupSettingsBody, request: Request) -> dict:
    """Admin: update top-up settings. Audit-logged."""
    admin_email = require_admin(request)
    try:
        return topups_mod.update_settings(body.model_dump(exclude_unset=True), admin_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/safety/events")
def admin_safety_events(request: Request, limit_key: str | None = None,
                        user_id: str | None = None, limit: int = 100) -> dict:
    """Admin: every safety block, newest first. Optional
    ?limit_key= / ?user_id= filters. Never exposed to users."""
    require_admin(request)
    return {"events": usage_limits_mod.list_safety_events(
        limit_key=limit_key, user_id=user_id, limit=limit)}


@app.get("/api/admin/users/{user_id}/safety-events")
def admin_user_safety_events(user_id: str, request: Request) -> dict:
    """Admin: the safety blocks for one user, newest first."""
    require_admin(request)
    return {"events": usage_limits_mod.list_safety_events(user_id=user_id)}


@app.get("/api/admin/abuse-flags")
def admin_abuse_flags(request: Request, status: str | None = None) -> dict:
    """Admin: abuse flags for review (flagged, never auto-banned).
    Optional ?status= filter."""
    require_admin(request)
    return {"flags": usage_limits_mod.list_abuse_flags(status=status)}


@app.post("/api/admin/abuse-flags/{flag_id}/action")
def admin_abuse_flag_action(flag_id: str, body: AbuseFlagActionRequest, request: Request) -> dict:
    """Admin: act on an abuse flag — review / dismiss / warn /
    limit / suspend. The action is recorded and audit-logged. No
    action here bans a user automatically; a suspension is a
    separate admin decision."""
    admin_email = require_admin(request)
    try:
        flag = usage_limits_mod.act_on_abuse_flag(flag_id, body.action, body.note)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if flag is None:
        raise HTTPException(status_code=404, detail=f"Unknown abuse flag: {flag_id}.")
    admin_audit_mod.log_admin_event(
        "abuse_flag_action",
        f"Abuse flag {flag_id} ({flag.get('user_id')}) actioned: {body.action}"
        + (f" — {body.note}" if body.note else "") + ".",
        admin_email)
    return {"flag": flag}


@app.get("/api/flags")
def public_flags() -> dict:
    """Feature flags (public — the frontend hides or disables the
    actions for flags that are off; the server enforces them too)."""
    return {"flags": flags_mod.all_flags()}


@app.get("/api/payments/gateways")
def public_gateways() -> list[dict]:
    """Payment gateways + which are configured. No keys are ever
    returned — configured is a boolean only."""
    return payments_mod.list_gateways()


@app.post("/api/payments/order", status_code=201)
def create_payment_order(body: PaymentOrderRequest, request: Request, user_email: str = Depends(_identity_email)) -> dict:
    """Create a server-side payment order for a plan upgrade. The
    amount comes from plans.json + the user's country — the client
    never sends an amount. Any amount/price/currency/discount field
    in the request body is not part of the schema and is ignored.
    501 when no gateway is configured. 502 when every configured
    gateway failed. When the picked gateway fails, the server
    automatically falls back to the next configured gateway in the
    admin's priority order — and the response names the gateway
    actually used (gateway_used / fallback_used). An
    Idempotency-Key header makes a double-submit return the same
    pending order."""
    try:
        return payments_mod.create_order_with_fallback(
            body.gateway, user_email, body.plan_slug, body.billing,
            idempotency_key=request.headers.get("Idempotency-Key"),
            phone=body.phone)
    except payments_mod.PaymentNotConfigured as e:
        raise HTTPException(status_code=501, detail=str(e)) from e
    except payments_mod.PaymentError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/payments/order/{order_id}")
def get_payment_order(order_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The user's own order (status + amount). Someone else's order
    id is a 404 — orders never leak across users."""
    order = payments_mod.get_order(order_id)
    if order is None or order.get("email") != user_email:
        raise HTTPException(status_code=404, detail=f"Unknown order: {order_id}.")
    return payments_mod._public_order(order)


@app.post("/api/payments/order/{order_id}/finalize")
def finalize_payment_order(order_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Finish a payment after the buyer returns from the gateway.
    PayPal: the server captures the approved order. PhonePe: the
    server checks the payment status. Both amount-check and
    activate exactly once, the same as a webhook. Other gateways
    complete through their webhook only (422)."""
    order = payments_mod.get_order(order_id)
    if order is None or order.get("email") != user_email:
        raise HTTPException(status_code=404, detail=f"Unknown order: {order_id}.")
    try:
        order, activated = payments_mod.finalize_order(order)
    except payments_mod.PaymentNotConfigured as e:
        raise HTTPException(status_code=501, detail=str(e)) from e
    except payments_mod.PaymentError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"ok": True, "order": payments_mod._public_order(order), "activated": activated}


@app.post("/api/payments/webhook/{gateway}")
async def payment_webhook(gateway: str, request: Request) -> dict:
    """Gateway webhook (server-side verification only). The signature
    is checked against the stored secret for that gateway; a bad
    signature is a 401 and nothing activates. A verified payment is
    amount-checked against the stored order and activates the plan
    exactly once (replayed webhooks are harmless)."""
    if gateway not in payments_mod.GATEWAYS:
        raise HTTPException(status_code=404, detail=f"Unknown gateway: {gateway}.")
    raw = await request.body()
    headers = dict(request.headers)
    # Recurring (Razorpay Subscriptions) events go to the billing
    # handler first: the gateway charges on its own schedule and
    # this endpoint only extends the plan from a signature-verified
    # event. Anything that is not a subscription event falls through
    # to the one-time payment path below, unchanged.
    if gateway == "razorpay":
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            parsed = {}
        event = str(parsed.get("event") or "")
        if event.startswith("subscription.") or event.startswith("refund.") or event == "payment.refunded":
            try:
                result = razorpay_mod.handle_webhook(raw, headers)
            except razorpay_mod.PaymentError as e:
                raise HTTPException(status_code=401, detail=str(e)) from e
            except razorpay_mod.RazorpayError as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
            return {"ok": True, "recurring": True, "event": event, **result}
    try:
        order, info = payments_mod.verify_webhook(gateway, raw, headers)
    except payments_mod.PaymentError as e:
        raise HTTPException(status_code=401, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # The event key makes the same gateway event process exactly
    # once (replay / double delivery / concurrent duplicates).
    event_key = f"{gateway}:{info.get('gateway_payment_id')}:{info.get('event')}"
    try:
        activated_order, activated = payments_mod.activate_order(
            order, info["gateway_payment_id"], info["amount_minor"], info["currency"],
            event_key=event_key)
    except ValueError as e:
        # The buyer is known (the stored order) — tell them the
        # payment did not go through. A bad signature never reaches
        # here, so no untrusted payload can trigger a notice.
        notifications_mod.notify_user(
            str(order.get("email") or ""), "payment", "Payment failed",
            f"Your payment for the {order.get('plan_slug')} plan could not be "
            f"completed: {e}", "/dashboard/upgrade")
        # Out-of-band webhook alert to the admin (fire-and-forget:
        # never breaks this response). Payload carries only the
        # order id / plan / gateway — no amounts, no card data, no
        # raw gateway payload, no buyer email.
        alerts_mod.fire(
            "payment_failed",
            f"Payment failed for order {order.get('order_id')} "
            f"({order.get('plan_slug')} via {payments_mod.GATEWAYS[gateway]['name']}).",
            extra={"order_id": order.get("order_id"),
                   "plan_slug": order.get("plan_slug"), "gateway": gateway,
                   "reason": str(e)},
        )
        raise HTTPException(status_code=422, detail=str(e)) from e
    if activated:
        plan = get_plan(activated_order.get("plan_slug") or "") or get_plan("starter")
        notifications_mod.notify_user(
            str(activated_order.get("email") or ""), "payment",
            f"Your {plan.name} plan is active",
            f"Payment verified — your {plan.name} plan is now active "
            f"({activated_order.get('billing', 'monthly')} billing).",
            "/dashboard/upgrade")
    return {"ok": True, "order_id": activated_order["order_id"],
            "status": activated_order["status"], "activated": activated}


@app.get("/api/admin/credits")
def admin_list_credits(request: Request) -> dict:
    """All users' credit balances (admin only)."""
    require_admin(request)
    return {"balances": credits_mod.list_balances()}


@app.get("/api/admin/credits/{email}")
def admin_get_credits(email: str, request: Request) -> dict:
    """One user's balance + ledger (admin only)."""
    require_admin(request)
    return {
        "balance": credits_mod.get_balance(email),
        "ledger": credits_mod.get_ledger(email),
    }


@app.post("/api/admin/credits/grant")
def admin_grant_credits(body: CreditsGrantRequest, request: Request) -> dict:
    """Admin top-up (audit-logged). WEEKLY-ONLY: the monthly credits
    grant is disabled — grant Extra minutes instead (POST
    /api/admin/users/{id}/grant-minutes or /topup)."""
    require_admin(request)
    if credits_mod.weekly_only_limits():
        raise HTTPException(
            status_code=422,
            detail="The monthly credits system is disabled (weekly-only limits). Grant Extra minutes instead: POST /api/admin/users/{id}/grant-minutes.")
    try:
        return credits_mod.grant(body.email, body.minutes, body.clips, reason=body.reason, admin_email="admin")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/admin/credits/adjust")
def admin_adjust_credits(body: CreditsAdjustRequest, request: Request) -> dict:
    """Admin adjust of the granted bucket only (audit-logged). Plan
    quota is never touched; the balance never goes below zero.
    WEEKLY-ONLY: disabled — the monthly credits system is off."""
    require_admin(request)
    if credits_mod.weekly_only_limits():
        raise HTTPException(
            status_code=422,
            detail="The monthly credits system is disabled (weekly-only limits). Adjust Extra minutes from the Top-ups admin page instead.")
    try:
        return credits_mod.adjust_grant(body.email, body.minutes_delta, body.clips_delta, reason=body.reason, admin_email="admin")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/users")
def admin_users_list(request: Request, limit: int = 50, offset: int = 0, search: str | None = None) -> dict:
    """Admin users dashboard (read-only): every real user from the
    Supabase Admin API joined with plan / status / storage / credits.
    Server-side pagination (limit/offset) + email search. Unconfigured
    auth -> 501; bad admin token -> 401 (require_admin)."""
    require_admin(request)
    try:
        return admin_users_mod.list_users(search=search, limit=limit, offset=offset)
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


@app.get("/api/admin/subscriptions")
def admin_list_subscriptions(request: Request) -> dict:
    """All users' plans (admin only)."""
    require_admin(request)
    return {"subscriptions": subscriptions_mod.list_subscriptions()}


@app.post("/api/admin/users/{email}/plan")
def admin_set_user_plan(email: str, body: SetUserPlanRequest, request: Request) -> dict:
    """Admin sets a user's plan (audit-logged). The admin panel also
    uses this after a verified payment outside the webhooks."""
    require_admin(request)
    try:
        result = subscriptions_mod.set_plan(email, body.plan_slug, billing=body.billing, actor="admin")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    plan = get_plan(body.plan_slug) or get_plan("starter")
    notifications_mod.notify_user(
        email, "plan", f"Your plan changed to {plan.name}",
        f"Your ShortSage plan is now {plan.name} ({body.billing} billing).",
        "/dashboard/upgrade")
    return result


@app.post("/api/admin/users/{email}/cancel")
def admin_cancel_user_plan(email: str, request: Request) -> dict:
    """Admin cancels a user's paid plan back to the free plan."""
    require_admin(request)
    result = subscriptions_mod.cancel_to_free(email)
    notifications_mod.notify_user(
        email, "plan", "Your plan changed to Free",
        "Your paid plan was cancelled — you are back on the free plan.",
        "/dashboard/upgrade")
    return result


# --- User bans (Part 6) ------------------------------------------------------
# Manual ban/unban, admin only, audit-logged. A ban is a server-side
# blocklist entry in backend/data/user_bans.json — login and every
# authenticated API call refuse a banned email with the ban reason +
# support contact (see _enforce_not_banned). Unban restores the
# account fully.

def _user_exists(email: str) -> bool:
    """True when the email is a real Supabase user. When auth is not
    configured the Admin API cannot answer, so existence cannot be
    verified — the ban is still recorded (an admin may ban an address
    before its account exists); the admin users list itself answers
    501 in that state, so this is the honest fallback."""
    if not supabase_auth_mod.service_configured():
        return True
    try:
        users = supabase_auth_mod.admin_list_all_users()
    except supabase_auth_mod.SupabaseAuthError:
        return True
    email = (email or "").strip().lower()
    return any((u.get("email") or "").strip().lower() == email for u in users if isinstance(u, dict))


@app.post("/api/admin/users/{email}/ban")
def admin_ban_user(email: str, body: BanUserRequest, request: Request) -> dict:
    """Ban a user. The reason is REQUIRED (missing/blank -> 422 via
    the model + the strip check). Banning an unknown email -> 404.
    Writes the ban store + an audit row."""
    admin_email = require_admin(request)
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=422, detail="A valid user email is required.")
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail="A ban reason is required.")
    if not _user_exists(email):
        raise HTTPException(status_code=404, detail=f"No user with email '{email}'.")
    entry = user_bans_mod.ban_user(email, reason, banned_by=admin_email)
    admin_audit_mod.log_admin_event("user_banned", f"Banned {email} — reason: {reason}", admin_email)
    return {"email": email, "banned": True, "reason": entry["reason"],
            "banned_at": entry["banned_at"], "banned_by": entry["banned_by"]}


@app.post("/api/admin/users/{email}/unban")
def admin_unban_user(email: str, request: Request) -> dict:
    """Lift a ban. Unbanning a user who is not banned -> 404 (a clear
    'nothing to lift' answer, not a silent no-op). Writes an audit
    row; the account works again immediately (login + API calls)."""
    admin_email = require_admin(request)
    email = (email or "").strip().lower()
    if not user_bans_mod.unban_user(email):
        raise HTTPException(status_code=404, detail=f"No ban to lift for '{email}' — the user is not banned.")
    admin_audit_mod.log_admin_event("user_unbanned", f"Unbanned {email}.", admin_email)
    return {"email": email, "banned": False, "detail": f"Unbanned {email}."}


@app.get("/api/admin/payments/gateways")
def admin_list_gateways(request: Request) -> list[dict]:
    """Gateway config status (admin only). Key values are never
    returned — configured is a boolean per field."""
    require_admin(request)
    return payments_mod.list_gateways()


@app.get("/api/admin/payments/balances")
def admin_gateway_balances(request: Request) -> dict:
    """Real gateway balances (admin only, server-side). Each row is
    {gateway, name, status, balance, currency, note}: "ok" carries
    the balance exactly as the gateway returned it; "not_supported"
    means the gateway has no balance API (never a number);
    "not_configured" means no keys are saved; "error" carries the
    gateway's own message. Read-only — no audit row is written."""
    require_admin(request)
    return {"balances": payments_mod.get_gateway_balances()}


@app.get("/api/admin/payments/priority")
def admin_get_gateway_priority(request: Request) -> dict:
    """The gateway fallback priority order (admin only)."""
    require_admin(request)
    return {"order": payments_mod.get_gateway_priority(),
            "default": list(payments_mod.DEFAULT_GATEWAY_PRIORITY)}


@app.put("/api/admin/payments/priority")
def admin_set_gateway_priority(body: GatewayPriorityUpdate, request: Request) -> dict:
    """Save the gateway fallback priority (admin only). Must list
    every gateway exactly once. Audit-logged."""
    require_admin(request)
    try:
        order = payments_mod.set_gateway_priority(body.order)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"ok": True, "order": order}


@app.patch("/api/admin/payments/gateways/{gateway}")
def admin_set_gateway_keys(gateway: str, body: GatewayKeysUpdate, request: Request) -> dict:
    """Admin saves gateway keys (write-only, 0600, audit-logged)
    and/or switches the gateway on/off. Only the fields for that
    gateway are accepted; a key value is never returned by any
    endpoint. Disabling a gateway never deletes its keys, so it can
    be switched back on without re-pasting them."""
    require_admin(request)
    if gateway not in payments_mod.GATEWAYS:
        raise HTTPException(status_code=404, detail=f"Unknown gateway: {gateway}.")
    enabled = body.enabled
    if enabled is not None:
        try:
            payments_mod.set_gateway_enabled(gateway, bool(enabled))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    fields = [f for f, _ in payments_mod.GATEWAY_KEY_FIELDS.get(gateway, [])] \
        + list(payments_mod.GATEWAY_OPTIONAL_FIELDS.get(gateway, []))
    keys = {f: v for f, v in body.model_dump().items() if f in fields and v is not None}
    if keys:
        try:
            payments_mod.set_gateway_keys(gateway, keys)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    if enabled is None and not keys:
        raise HTTPException(status_code=422, detail=f"No {payments_mod.GATEWAYS[gateway]['name']} key fields were provided.")
    return {"ok": True, "gateway": gateway, "configured": payments_mod.gateway_configured(gateway),
            "enabled": payments_mod.gateway_enabled(gateway)}


@app.get("/api/admin/payments/orders")
def admin_list_orders(request: Request) -> dict:
    """All payment orders (admin only)."""
    require_admin(request)
    return {"orders": [payments_mod._public_order(o) for o in payments_mod.list_orders()]}


@app.get("/api/admin/payments/orders/{order_id}")
def admin_get_order(order_id: str, request: Request) -> dict:
    """One payment order (admin only)."""
    require_admin(request)
    order = payments_mod.get_order(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail=f"Unknown order: {order_id}.")
    return payments_mod._public_order(order)


@app.post("/api/admin/payments/orders/{order_id}/refund")
def admin_refund_order(order_id: str, body: RefundRequest, request: Request) -> dict:
    """Refund a paid order, admin-only, server-side. The refund goes
    through the gateway's own API for the STORED order amount; on
    success the order becomes 'refunded' and the buyer's plan is
    reversed to the free plan (only when they still hold the plan
    this order bought). Idempotent — refunding an already-refunded
    order returns the existing refund. 422 for an unpaid order,
    502 when the gateway refuses."""
    admin_email = require_admin(request)
    # The admin email for the audit log: the session token carries
    # it; a raw ADMIN_TOKEN has no email, so it logs as "admin".
    try:
        order, refunded = payments_mod.refund_order(order_id, body.reason or "", admin_email)
    except payments_mod.PaymentNotConfigured as e:
        raise HTTPException(status_code=501, detail=str(e)) from e
    except payments_mod.PaymentError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if refunded:
        # Bell for the buyer (refund + plan reversal) and the admin.
        buyer = str(order.get("email") or "")
        plan = get_plan(order.get("plan_slug") or "") or get_plan("starter")
        notifications_mod.notify_user(
            buyer, "refund", "Your payment was refunded",
            f"Your {plan.name} payment of {order.get('amount_major')} "
            f"{order.get('currency')} was refunded in full"
            + (f" ({body.reason})." if body.reason else ".")
            + " Your plan is back to the free plan.",
            "/dashboard/upgrade")
        notifications_mod.notify_admin(
            "refund", "Refund issued",
            f"Order {order_id} ({buyer}, {plan.name}) was refunded in full"
            + (f" — reason: {body.reason}." if body.reason else "."),
            "/handrika/payments")
    return {"ok": True, "order": payments_mod._public_order(order), "refunded": refunded}


@app.get("/api/admin/payments/audit")
def admin_payments_audit(request: Request, limit: int = 100) -> dict:
    """Payment audit log, newest first (admin only): order created,
    webhook received/verified/rejected, signature results, amount
    checks, activations, duplicates, expiry refusals, refunds."""
    require_admin(request)
    return {"events": payments_mod.list_audit(limit)}


@app.get("/api/admin/audit")
def admin_audit_log(request: Request, limit: int = 100, source: str | None = None) -> dict:
    """Combined audit log, newest first (admin only): every admin
    action (admin_audit.log) plus the payment, credit, country,
    device and security-event logs. Read-only — there is no endpoint
    that edits or deletes audit entries. ``source`` filters to one
    log (admin/payments/credits/country/devices/security); ``limit``
    caps at 200."""
    require_admin(request)
    return {"events": admin_audit_mod.list_combined(limit, source)}


@app.get("/api/admin/flags")
def admin_list_flags(request: Request) -> dict:
    """Feature flags (admin only)."""
    require_admin(request)
    return {"flags": flags_mod.all_flags()}


@app.patch("/api/admin/flags")
def admin_set_flags(body: FlagsUpdateRequest, request: Request) -> dict:
    """Flip feature flags (admin only). A snapshot of the previous
    settings is taken first, so rollback can restore them."""
    admin_email = require_admin(request)
    versions_mod.snapshot("Before feature flag change")
    try:
        result = {"flags": flags_mod.set_flags(body.flags)}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("flags_updated", f"Feature flags updated ({', '.join(f'{k}={v}' for k, v in body.flags.items())}).", admin_email)
    return result


@app.get("/api/admin/versions")
def admin_list_versions(request: Request) -> dict:
    """Version history: builds + settings snapshots (admin only)."""
    require_admin(request)
    return {"entries": versions_mod.list_entries(50)}


@app.post("/api/admin/versions/{snapshot_id}/rollback")
def admin_rollback(snapshot_id: str, request: Request) -> dict:
    """Restore a settings snapshot (plans + flags only). This NEVER
    touches user data — no credits, subscriptions, payments,
    projects, clips or accounts are changed. The response says so
    explicitly."""
    admin_email = require_admin(request)
    try:
        result = versions_mod.rollback(snapshot_id)
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("version_rollback", f"Settings rolled back to snapshot {snapshot_id} ({', '.join(result.get('restored') or []) or 'nothing'} restored; user data untouched).", admin_email)
    return result


# --- Notifications ---
# In-app notifications (bell) for users AND the admin. Created and
# stored server-side only — the frontend only displays them. Every
# notify call is wrapped so a notification never breaks the action
# that triggered it (see notifications.py). A new release or a new
# Terms version is announced by the admin through the broadcast
# endpoint — the broadcast IS the trigger (there is no automatic
# TERMS_VERSION watcher; the admin announces it when it ships).
#
# Email: on broadcasts of type "update" and on refund/payment
# events the email hook fires when SMTP is configured. SMTP is NOT
# configured today (see email.py) — in that case email_status is
# recorded honestly as "skipped-no-smtp" and the in-app
# notification still delivers. An email failure never blocks or
# fails the in-app notification.
@app.get("/api/notifications")
def list_notifications(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's own notifications, newest first.
    Another user's notifications are never visible here."""
    return {"notifications": notifications_mod.list_for(user_email)}


@app.get("/api/notifications/unread-count")
def notifications_unread_count(user_email: str = Depends(_identity_email)) -> dict:
    """Unread count for the bell badge."""
    return {"unread_count": notifications_mod.unread_count(user_email)}


@app.post("/api/notifications/{notification_id}/read")
def read_notification(notification_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Mark one notification read. Only the owner can mark it —
    marking someone else's returns 404 (never leaks existence)."""
    if not notifications_mod.mark_read(notification_id, user_email):
        raise HTTPException(status_code=404, detail="Notification not found.")
    return {"ok": True}


@app.post("/api/notifications/read-all")
def read_all_notifications(user_email: str = Depends(_identity_email)) -> dict:
    """Mark all of the signed-in user's notifications read."""
    return {"ok": True, "marked_read": notifications_mod.mark_all_read(user_email)}


@app.get("/api/admin/notifications")
def admin_list_notifications(request: Request) -> dict:
    """The admin inbox (admin only) — everything addressed to
    "admin", newest first, plus delivery status (email_status)."""
    require_admin(request)
    return {"notifications": notifications_mod.list_for("admin")}


@app.post("/api/admin/notifications/{notification_id}/read")
def admin_read_notification(notification_id: str, request: Request) -> dict:
    """Mark one admin-inbox notification read (admin only)."""
    require_admin(request)
    if not notifications_mod.mark_read(notification_id, "admin"):
        raise HTTPException(status_code=404, detail="Notification not found.")
    return {"ok": True}


@app.post("/api/admin/notifications/read-all")
def admin_read_all_notifications(request: Request) -> dict:
    """Mark all admin-inbox notifications read (admin only)."""
    require_admin(request)
    return {"ok": True, "marked_read": notifications_mod.mark_all_read("admin")}


@app.post("/api/admin/notifications/broadcast")
def admin_broadcast_notifications(body: NotificationBroadcastRequest, request: Request) -> dict:
    """Admin broadcasts an announcement to "all" | "paid" | "free" |
    one email address. Fans out into one notification row per
    recipient (each user gets their own read state). The response
    reports the recipients and how many emails were actually sent
    vs skipped (no SMTP) — never claims a send that did not happen."""
    admin_email = require_admin(request)
    try:
        result = notifications_mod.broadcast(
            body.audience, body.type, body.title, body.body, body.link)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("notifications_broadcast", f"Broadcast '{body.title}' to '{body.audience}' ({result.get('recipients', '?')} recipients, {result.get('emails_sent', 0)} emails sent).", admin_email)
    return result


# --- Beta features (early access, percentage rollout) ---
# A beta feature is rolled out by PERCENTAGE per tier: the admin
# sets free_rollout_percent (0-100, default 0 — never all free
# users) and paid_rollout_percent (0-100, default 100 — all paid
# users). Assignment is deterministic per (user, feature) from
# sha256(email + feature id) -> bucket 0-99, so the same user gets
# the same answer every time. Tier comes from the plan: Starter is
# free, any paid plan is paid.
#
# NO upsell, NO teasing: GET /api/beta-features lists only the
# features the caller actually gets — a user who does not get a
# feature simply does not see it. There is no "subscribe to access
# early access" wording anywhere.
#
# Graduation: POST /api/admin/beta-features/{id}/release rolls the
# feature out to ALL users (both percents to 100, status
# "released" — the Beta badge comes off) and notifies all users.
# The registry starts EMPTY; the admin adds features as they ship.
@app.get("/api/beta-features")
def list_my_beta_features(user_email: str = Depends(_identity_email)) -> dict:
    """The beta features THIS user actually gets (each row carries
    "status": "beta" -> show the Beta badge; "released" -> no
    badge). Features they do not get are not listed at all."""
    return {"features": beta_mod.visible_for(user_email)}


@app.get("/api/admin/beta-features")
def admin_list_beta_features(request: Request) -> dict:
    """Admin view: every feature with both rollout percents plus
    how many users each tier currently includes (estimated from the
    known accounts)."""
    require_admin(request)
    features = []
    for feature in beta_mod.list_features():
        row = beta_mod._public(feature)
        row["recipients"] = beta_mod.recipient_counts(feature)
        features.append(row)
    return {"features": features}


@app.post("/api/admin/beta-features", status_code=201)
def admin_create_beta_feature(body: BetaFeatureCreate, request: Request) -> dict:
    """Admin creates a beta feature. Enabling it (enabled=true)
    notifies the users who actually get it; a disabled feature
    notifies nobody."""
    admin_email = require_admin(request)
    try:
        feature = beta_mod.create_feature(
            body.name, description=body.description, enabled=body.enabled,
            free_rollout_percent=body.free_rollout_percent,
            paid_rollout_percent=body.paid_rollout_percent)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if feature["enabled"]:
        beta_mod.notify_recipients(feature)
    admin_audit_mod.log_admin_event("beta_feature_created", f"Beta feature '{body.name}' created (enabled={feature['enabled']}, free {body.free_rollout_percent}%, paid {body.paid_rollout_percent}%).", admin_email)
    return {"feature": beta_mod._public(feature)}


@app.patch("/api/admin/beta-features/{feature_id}")
def admin_update_beta_feature(feature_id: str, body: BetaFeatureUpdate, request: Request) -> dict:
    """Admin patches a beta feature (name, description, enabled,
    either rollout percent). Flipping disabled -> enabled notifies
    the users who get it."""
    admin_email = require_admin(request)
    try:
        updated = beta_mod.update_feature(feature_id, body.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=404, detail="Beta feature not found.")
    if body.enabled is True:
        beta_mod.notify_recipients(updated)
    admin_audit_mod.log_admin_event("beta_feature_updated", f"Beta feature {feature_id} updated ({', '.join(sorted(body.model_dump(exclude_none=True)))}).", admin_email)
    return {"feature": beta_mod._public(updated)}


@app.delete("/api/admin/beta-features/{feature_id}")
def admin_delete_beta_feature(feature_id: str, request: Request) -> dict:
    """Admin deletes a beta feature from the registry."""
    admin_email = require_admin(request)
    if not beta_mod.delete_feature(feature_id):
        raise HTTPException(status_code=404, detail="Beta feature not found.")
    admin_audit_mod.log_admin_event("beta_feature_deleted", f"Beta feature {feature_id} deleted.", admin_email)
    return {"ok": True}


@app.post("/api/admin/beta-features/{feature_id}/release")
def admin_release_beta_feature(feature_id: str, request: Request) -> dict:
    """Admin graduates a beta feature to ALL users: both rollout
    percents go to 100, status becomes "released" (the Beta badge
    comes off for everyone), and every user is notified about the
    release. One-way — there is no unrelease; disable the feature
    instead if it must be pulled."""
    admin_email = require_admin(request)
    released = beta_mod.release_to_all(feature_id)
    if released is None:
        raise HTTPException(status_code=404, detail="Beta feature not found.")
    admin_audit_mod.log_admin_event("beta_feature_released", f"Beta feature {feature_id} released to all users (both rollout percents 100%).", admin_email)
    return {"feature": released}
