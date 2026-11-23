"""ShortSage backend — Phase 1 + admin-configurable plans / retention / SMTP.

Auth is REAL: register/login/Google go to Supabase Auth (see
backend/app/supabase_auth.py). No login is ever faked. Plans/health/version
are real and read from backend/data/plans.json. Admin edits require
X-Admin-Token matching ADMIN_TOKEN; if no ADMIN_TOKEN is set, admin
endpoints return 501 honestly instead of allowing silent edits.
"""
import logging
import os
import uuid

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse

from . import admin_audit as admin_audit_mod
from . import admin_auth as admin_auth_mod
from . import admin_storage as admin_storage_mod
from . import admin_users as admin_users_mod
from . import alerts as alerts_mod
from . import anticheat as anticheat_mod
from . import ai_providers as ai_providers_mod
from . import custom_ai as custom_ai_mod
from . import analysis as analysis_mod
from . import auth_methods as auth_methods_mod
from . import terms_agreement as terms_agreement_mod
from . import auth_password as auth_password_mod
from . import beta as beta_mod
from . import captions as captions_mod
from . import clip_duration as clip_duration_mod
from . import credits as credits_mod
from . import emergency as emergency_mod
from . import flags as flags_mod
from . import password_reset as password_reset_mod
from . import pages as pages_mod
from . import payments as payments_mod
from . import recovery_pin as recovery_pin_mod
from . import country as country_mod
from . import devices as devices_mod
from . import email as email_mod
from . import maintenance as maintenance_mod
from . import notifications as notifications_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import queue as queue_mod
from . import rate_limits as rate_limits_mod
from . import ratios as ratios_mod
from . import render as render_mod
from . import clips_editor as clips_editor_mod
from . import combine as combine_mod
from . import connections as connections_mod
from . import referrals as referrals_mod
from . import security as security_mod
from . import storage as storage_mod
from . import storage_sweep as storage_sweep_mod
from . import storage_usage as storage_usage_mod
from . import subscriptions as subscriptions_mod
from . import supabase_auth as supabase_auth_mod
from . import uploads as uploads_mod
from . import versions as versions_mod
from . import watermark as watermark_mod
from . import youtube_publish as youtube_publish_mod
from . import instagram_publish as instagram_publish_mod
from . import facebook_publish as facebook_publish_mod
from . import tiktok_publish as tiktok_publish_mod
from . import live_watch as live_watch_mod
from . import turnstile as turnstile_mod
from . import social_links as social_links_mod
from . import user_bans as user_bans_mod
from .emergency import EmergencyMiddleware, EmergencySettings, EmergencyUpdate, LockdownRequest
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
    InstagramPublishRequest,
    FacebookPublishRequest,
    TiktokClientRequest,
    TiktokExchangeRequest,
    TiktokPublishRequest,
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

# Phase 8A — Live Watch (watch-only): router + boot sweep. The sweep
# marks sessions left `watching` by a restart as `interrupted` and
# settles their credits; watches never auto-resume.
app.include_router(live_watch_mod.router)
live_watch_mod.mark_interrupted_on_boot()

# Phase 6: record this build in the version history (once per process).
versions_mod.record_build(VERSION, PHASE)

# Middleware order (last added runs FIRST, so execution order is the
# reverse of the adds below): CORS (outermost) -> SecurityHeaders
# (headers on every response, incl. 429/503) -> Emergency (intrusion
# detection + lockdown 503 on mutating calls) -> Maintenance (503
# short-circuit while updating) -> RateLimit -> route. CORS stays
# outermost so a browser fetch still sees its headers on an error
# response instead of a CORS error. See rate_limits.py / security.py /
# maintenance.py / emergency.py.
app.add_middleware(RateLimitMiddleware)
app.add_middleware(MaintenanceMiddleware)
app.add_middleware(EmergencyMiddleware)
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


def auth_configured() -> bool:
    return bool(
        os.getenv("SUPABASE_URL")
        and os.getenv("SUPABASE_ANON_KEY")
        and os.getenv("SUPABASE_SERVICE_KEY")
    )


def _not_configured() -> HTTPException:
    return HTTPException(status_code=501, detail="Auth not configured — set Supabase keys (SUPABASE_URL and SUPABASE_SERVICE_KEY) in the backend environment.")


def require_admin(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> None:
    """Admin gate: the header must match ADMIN_TOKEN, OR be a valid
    admin session token from POST /api/admin/login (the separate admin
    login page). No token configured -> 501 (honest, never an open
    admin). Wrong token -> 401."""
    expected = os.getenv("ADMIN_TOKEN")
    if not expected:
        raise HTTPException(status_code=501, detail="Admin access is not configured — set ADMIN_TOKEN in the backend environment.")
    if x_admin_token and x_admin_token == expected:
        return
    if x_admin_token and admin_auth_mod.verify_admin_session(x_admin_token):
        return
    raise HTTPException(status_code=401, detail="Admin token missing or invalid.")


def _admin_email(x_admin_token: str | None) -> str:
    """Who an admin action is attributed to in the audit log: the
    signed-in admin's email when the request carries a session token
    from POST /api/admin/login, else "admin" (the raw ADMIN_TOKEN
    carries no identity)."""
    if x_admin_token:
        email = admin_auth_mod.verify_admin_session(x_admin_token)
        if email:
            return email
    return "admin"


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


def _admin_token_valid(x_admin_token: str | None) -> bool:
    """True when the header is the raw ADMIN_TOKEN or a valid admin
    session token. No error is raised — callers decide what to do
    when the token is absent or wrong."""
    expected = os.getenv("ADMIN_TOKEN")
    if x_admin_token and expected and x_admin_token == expected:
        return True
    return bool(x_admin_token and admin_auth_mod.verify_admin_session(x_admin_token))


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
    """422 with a plain message when the user cannot afford the work."""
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

@app.get("/api/plans", response_model=list[Plan])
def list_plans() -> list[Plan]:
    return load_plans()


@app.get("/api/plans/{slug}", response_model=Plan)
def get_plan_by_slug(slug: str) -> Plan:
    # Identifier allowlist (security.py): a slug with quotes/SQL in it
    # is invalid input (422), never a lookup — it can never reach a query.
    try:
        security_mod.validate_code(slug, "plan slug")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    plan = get_plan(slug)
    if plan is None:
        raise HTTPException(status_code=404, detail=f"Unknown plan: {slug}.")
    return plan


@app.get("/api/admin/plans", response_model=list[Plan])
def admin_list_plans(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> list[Plan]:
    require_admin(x_admin_token)
    return load_plans()


@app.patch("/api/admin/plans/{slug}", response_model=Plan)
def admin_update_plan(slug: str, body: PlanUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> Plan:
    require_admin(x_admin_token)
    try:
        security_mod.validate_code(slug, "plan slug")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Phase 6: snapshot the current settings BEFORE the change, so
    # rollback can restore the previous known-good state.
    versions_mod.snapshot(f"Before plan change: {slug}")
    updated = update_plan(slug, body)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Unknown plan: {slug}.")
    logger.info("Admin updated plan %s", slug)
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("plan_updated", f"Plan {slug} updated ({changed}).", _admin_email(x_admin_token))
    return updated


@app.post("/api/admin/plans", response_model=Plan, status_code=201)
def admin_create_plan(body: PlanCreate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> Plan:
    """Create a plan. Duplicate slug -> 409, malformed slug -> 422
    (identifier allowlist), missing/negative fields -> 422 (pydantic).
    Writes an audit row; the new plan shows in GET /api/admin/plans
    and on the public pricing page immediately."""
    require_admin(x_admin_token)
    try:
        security_mod.validate_code(body.slug, "plan slug")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if get_plan(body.slug) is not None:
        raise HTTPException(status_code=409, detail=f"A plan with slug '{body.slug}' already exists.")
    # Phase 6: snapshot the current settings BEFORE the change, so
    # rollback can restore the previous known-good state.
    versions_mod.snapshot(f"Before plan create: {body.slug}")
    created = create_plan(body)
    if created is None:  # lost a race with another create of the same slug
        raise HTTPException(status_code=409, detail=f"A plan with slug '{body.slug}' already exists.")
    logger.info("Admin created plan %s", body.slug)
    admin_audit_mod.log_admin_event("plan_created", f"Plan {body.slug} ({body.name}) created.", _admin_email(x_admin_token))
    return created


@app.delete("/api/admin/plans/{slug}", response_model=Plan)
def admin_delete_plan(slug: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> Plan:
    """Delete a plan — only when nobody is subscribed to it. With
    subscribers the delete is REFUSED (409) naming the subscriber
    count and pointing the admin at POST /api/admin/users/{email}/plan
    to move them first. Unknown slug -> 404. Writes an audit row."""
    require_admin(x_admin_token)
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
    admin_audit_mod.log_admin_event("plan_deleted", f"Plan {slug} ({plan.name}) deleted.", _admin_email(x_admin_token))
    return deleted


# --- Watermark: burned-in at render, text + logo separately toggled ---

@app.get("/api/watermark/settings", response_model=WatermarkPublicSettings)
def watermark_settings(plan_slug: str | None = None) -> WatermarkPublicSettings:
    """Public: what the renderer needs for a plan. ``watermark_on`` is
    False for Studio Pro / Enterprise — no filters are applied at all."""
    return watermark_mod.public_settings(plan_slug)


@app.get("/api/admin/watermark", response_model=WatermarkSettings)
def admin_get_watermark(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> WatermarkSettings:
    require_admin(x_admin_token)
    return watermark_mod.load_settings()


@app.patch("/api/admin/watermark", response_model=WatermarkSettings)
def admin_update_watermark(
    body: WatermarkSettingsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> WatermarkSettings:
    require_admin(x_admin_token)
    result = watermark_mod.update_settings(body)
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("watermark_updated", f"Watermark settings updated ({changed}).", _admin_email(x_admin_token))
    return result


@app.post("/api/admin/clips/{clip_id}/forensic")
def admin_create_forensic(
    clip_id: str, body: ForensicRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    """Generate + store the invisible forensic code for a clip.
    The code is only a code until the Phase 4 worker embeds its bits
    into the video (luma LSB) — ``embedded`` stays False until then."""
    require_admin(x_admin_token)
    result = watermark_mod.record_forensic_code(clip_id, body.user_id)
    admin_audit_mod.log_admin_event("forensic_code_created", f"Forensic code created for clip {clip_id} (user {body.user_id}).", _admin_email(x_admin_token))
    return result


@app.get("/api/admin/clips/{clip_id}/forensic")
def admin_get_forensic(
    clip_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    require_admin(x_admin_token)
    record = watermark_mod.get_forensic_code(clip_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"No forensic code stored for clip: {clip_id}.")
    return record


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
def admin_list_ratios(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> list[VideoRatio]:
    require_admin(x_admin_token)
    return ratios_mod.load_ratios()


@app.patch("/api/admin/ratios/{ratio_id}", response_model=VideoRatio)
def admin_update_ratio(
    ratio_id: str, body: RatioUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> VideoRatio:
    require_admin(x_admin_token)
    try:
        updated = ratios_mod.update_ratio(ratio_id, body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Unknown video ratio: {ratio_id}.")
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("ratio_updated", f"Video ratio {ratio_id} updated ({changed}).", _admin_email(x_admin_token))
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
def admin_list_caption_languages(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> list[CaptionLanguage]:
    require_admin(x_admin_token)
    return captions_mod.load_languages()


@app.post("/api/admin/captions/languages", response_model=CaptionLanguage, status_code=201)
def admin_add_caption_language(
    body: CaptionLanguageCreate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> CaptionLanguage:
    require_admin(x_admin_token)
    try:
        added = captions_mod.add_language(body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("caption_language_added", f"Caption language {body.code} ({body.name}) added.", _admin_email(x_admin_token))
    return added


@app.patch("/api/admin/captions/languages/{code}", response_model=CaptionLanguage)
def admin_update_caption_language(
    code: str, body: CaptionLanguageUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> CaptionLanguage:
    require_admin(x_admin_token)
    try:
        updated = captions_mod.update_language(code, body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Unknown caption language: {code}.")
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("caption_language_updated", f"Caption language {code} updated ({changed}).", _admin_email(x_admin_token))
    return updated


@app.delete("/api/admin/captions/languages/{code}")
def admin_delete_caption_language(
    code: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    require_admin(x_admin_token)
    error = captions_mod.delete_language(code)
    if error:
        # Core/default/unknown all fail as 422 except unknown -> 404.
        if error.startswith("Unknown"):
            raise HTTPException(status_code=404, detail=error)
        raise HTTPException(status_code=422, detail=error)
    admin_audit_mod.log_admin_event("caption_language_deleted", f"Caption language {captions_mod.normalise_code(code)} deleted.", _admin_email(x_admin_token))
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
    cf_ipcountry: str | None = Header(default=None, alias="CF-IPCountry"),
    x_country: str | None = Header(default=None, alias="X-Country"),
) -> dict:
    """IP country (Cloudflare CF-IPCountry when present). Used only to
    pre-fill the signup form — the user still picks the country once."""
    return country_mod.detect_country(cf_ipcountry, x_country)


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
    user_id: str, body: CountrySetRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    """Admin override — the only way to change a saved country.
    Audit-logged (see country_audit.log / audit_logs)."""
    require_admin(x_admin_token)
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
    # anything with — 422 with a plain message.
    _enforce_credits(user_email, minutes_needed=0.01, clips_needed=1)
    try:
        return analysis_mod.trigger_analysis(project_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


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
    max_clips = plan.clips_per_video if plan else 3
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
    clip cap are all 422s here, never silent downgrades. Phase 6:
    the cost (one clip + minutes per clip) is reserved BEFORE work
    starts and only committed for clips that actually render.
    Quality multiplier on minutes (2026-11-23): 720p/1080p = 1x,
    2K = 1.5x, 4K = 2x — from the ACTUAL output quality (min(source,
    plan cap), never upscaled), not the plan alone. Clips are
    never multiplied. The response reports the MULTIPLIED estimate
    (estimated_minutes + quality_multiplier + quality block with the
    real output dims, label, and effective minutes)."""
    user_email = _identity_email(x_user_email, authorization)
    _enforce_anticheat(email=user_email, ip=rate_limits_mod.client_ip(request))
    _enforce_flag("rendering")
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # Phase 6: the plan comes from the user's subscription, never
    # from the project's stored plan_slug (which only records the
    # plan at upload time).
    plan_slug = _effective_plan(user_email).slug
    analysis = analysis_mod.load_analysis(project_id)
    selected = (analysis or {}).get("selected") or []
    if body and body.clip_titles:
        wanted = set(body.clip_titles)
        selected = [c for c in selected if (c.get("title") or "") in wanted]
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
            reservation = credits_mod.reserve(user_email, est_minutes, len(selected), reason="render", ref=project_id, multiplier=quality_mult)
        except ValueError as e:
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
        return result
    except ValueError as e:
        if reservation is not None:
            credits_mod.release(reservation["id"])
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


# --- Opus-style publishing: YouTube --------------------------------------
# The OAuth client + refresh token are the channel owner's (the admin's).
# No real upload happens without a stored refresh token — the endpoint
# returns 501 instead of faking a publish.

@app.post("/api/admin/publish/youtube/client")
def admin_set_youtube_client(
    body: YoutubeClientRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Store the Google OAuth client (desktop type) for YouTube
    publishing. The secret is write-only — no GET ever returns it."""
    require_admin(x_admin_token)
    try:
        result = youtube_publish_mod.set_client(body.client_id, body.client_secret)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Values never logged — only that the client was (re)saved.
    admin_audit_mod.log_admin_event("youtube_client_saved", "YouTube OAuth client saved (client_id + client_secret replaced, stored 0600).", _admin_email(x_admin_token))
    return result


@app.get("/api/publish/youtube/auth-url")
def youtube_auth_url(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Google consent URL (youtube.upload scope). The admin opens it,
    signs in with the channel's Google account, and copies the code
    from the redirect address bar."""
    require_admin(x_admin_token)
    try:
        return {"auth_url": youtube_publish_mod.build_auth_url()}
    except ValueError as e:
        raise HTTPException(status_code=501, detail=str(e)) from e


@app.post("/api/publish/youtube/exchange")
def youtube_exchange(
    body: YoutubeExchangeRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Exchange the pasted auth code for tokens. The refresh token is
    stored 0600 — the app can upload from then on without another
    sign-in."""
    require_admin(x_admin_token)
    try:
        result = youtube_publish_mod.exchange_code(body.code)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("youtube_connected", f"YouTube account connected (channel: {result.get('channel_title') or 'unknown'}; refresh token stored 0600).", _admin_email(x_admin_token))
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
    immediately, and ShortSage can no longer upload to it."""
    try:
        removed = connections_mod.disconnect(user_email, provider)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not removed:
        raise HTTPException(status_code=404, detail=f"No {provider} account is connected.")
    return {"disconnected": True, "provider": provider}


@app.post("/api/clips/{clip_id}/publish/youtube")
def publish_clip_youtube(
    clip_id: str,
    body: YoutubePublishRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
) -> dict:
    _enforce_flag("publishing")
    """Upload one rendered clip to YouTube as a Short. Default privacy
    is private — the app never publishes publicly without being told.
    501 when YouTube is not connected yet."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    if clip.get("status") != "done":
        raise HTTPException(status_code=422, detail="Only a finished clip can be published.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    title = body.title or str(clip.get("title") or "ShortSage clip")
    # Per-user first: the signed-in user's OWN YouTube connection uploads
    # to their own channel. The owner's (admin) connection is the fallback
    # for the channel the admin connected. Neither connected -> 501 that
    # names both ways to connect.
    user_email = _signed_in_email(authorization, x_user_email)
    if user_email and connections_mod.get_youtube_tokens(user_email):
        try:
            return youtube_publish_mod.upload_video_as_user(
                user_email, str(path), title, body.description or "", body.privacy,
            )
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    if _admin_token_valid(x_admin_token) and youtube_publish_mod.is_connected():
        try:
            return youtube_publish_mod.upload_video(
                str(path), title, body.description or "", body.privacy,
            )
        except ValueError as e:
            message = str(e)
            status = 501 if ("not connected" in message or "not set up" in message) else 422
            raise HTTPException(status_code=status, detail=message) from e
    raise HTTPException(
        status_code=501,
        detail="YouTube is not connected yet — connect your own YouTube account in Settings, or connect the channel in the admin panel.",
    )


@app.get("/api/publish/instagram/accounts")
def instagram_accounts() -> dict:
    """Linked Instagram accounts that ShortSage can publish Reels to."""
    accounts = instagram_publish_mod.list_accounts()
    return {"connected": bool(accounts), "accounts": accounts}


@app.post("/api/clips/{clip_id}/publish/instagram")
def publish_clip_instagram(
    clip_id: str,
    body: InstagramPublishRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _enforce_flag("publishing")
    """Post one rendered clip as an Instagram Reel to the chosen linked
    account. 501 when no Instagram account is linked. The user pressed
    Publish for this clip with the account and caption shown — that
    press is the request to post."""
    require_admin(x_admin_token)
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
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _enforce_flag("publishing")
    """Post one rendered clip as a Facebook Reel — to the personal
    profile or to a managed Page. 501 when no Facebook account is
    linked. The user pressed Publish for this clip with the destination
    and caption shown — that press is the request to post."""
    require_admin(x_admin_token)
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
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Store the TikTok OAuth client (client key + client secret from
    the ShortSage app at developers.tiktok.com) for TikTok publishing.
    The secret is write-only — no GET ever returns it."""
    require_admin(x_admin_token)
    try:
        result = tiktok_publish_mod.set_client(body.client_key, body.client_secret)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Values never logged — only that the client was (re)saved.
    admin_audit_mod.log_admin_event("tiktok_client_saved", "TikTok OAuth client saved (client key + client secret replaced, stored 0600).", _admin_email(x_admin_token))
    return result


@app.get("/api/publish/tiktok/auth-url")
def tiktok_auth_url(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """TikTok consent URL (video.publish scope). The admin opens it,
    signs in with the TikTok account, and copies the code from the
    redirect address bar."""
    require_admin(x_admin_token)
    try:
        return {"auth_url": tiktok_publish_mod.build_auth_url()}
    except ValueError as e:
        raise HTTPException(status_code=501, detail=str(e)) from e


@app.post("/api/publish/tiktok/exchange")
def tiktok_exchange(
    body: TiktokExchangeRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Exchange the pasted auth code for tokens. The refresh token is
    stored 0600 — the app can upload from then on without another
    sign-in."""
    require_admin(x_admin_token)
    try:
        result = tiktok_publish_mod.exchange_code(body.code)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("tiktok_connected", f"TikTok account connected (account: {result.get('account_name') or 'unknown'}; tokens stored 0600).", _admin_email(x_admin_token))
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
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _enforce_flag("publishing")
    """Publish one rendered clip to TikTok as a Direct Post. Default
    privacy is SELF_ONLY ("Only me"). 501 when TikTok is not set up
    or not connected yet. The user pressed Publish for this clip with
    the title and privacy shown — that press is the request to post.
    The returned status is "published" only when TikTok says
    PUBLISH_COMPLETE; "processing" means the upload is still on
    TikTok's servers."""
    require_admin(x_admin_token)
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
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Admin sets the footer social links (YouTube / Instagram /
    Twitter / Facebook). Any field left empty hides that icon."""
    require_admin(x_admin_token)
    changed = body.model_dump(exclude_none=True)
    try:
        links = social_links_mod.save_links(changed)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("social_links_updated", f"Footer social links updated ({', '.join(sorted(changed)) or 'cleared'}).", _admin_email(x_admin_token))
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
    _q = _project_quality(_project, user_email, ratio_id=_clip.get("ratio") or None)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(max(0.0, float(body.end) - float(body.start)) / 60 * quality_mult, 2)
    reservation = None
    try:
        reservation = credits_mod.reserve(
            user_email, est_minutes,
            0, reason="trim", ref=clip_id, multiplier=quality_mult)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = clips_editor_mod.trigger_trim(
            clip_id,
            user_email=user_email,
            start=body.start,
            end=body.end,
            reservation_id=reservation["id"],
        )
        # Honest estimate: the MULTIPLIED minutes this trim will cost,
        # the real output quality, and what the balance covers at it.
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        return result
    except ValueError as e:
        credits_mod.release(reservation["id"])
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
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
        reservation = credits_mod.reserve(user_email, est_minutes, 0, reason="combine", ref=project_id, multiplier=quality_mult)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = combine_mod.trigger_combine(
            project_id,
            user_email=user_email,
            clip_ids=body.clip_ids,
            title=body.title,
            reservation_id=reservation["id"],
        )
        # Honest estimate: the MULTIPLIED minutes this combine will cost,
        # the real output quality, and what the balance covers at it.
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        return result
    except ValueError as e:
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
def admin_login(body: AdminLoginRequest) -> dict:
    """Separate admin login for /handrika/login. Checks the single
    admin email + password (PBKDF2 hash, never stored in plaintext)
    and returns a signed 24-hour session token. Wrong email/password
    gives the same 401 either way; 5 wrong attempts lock logins for
    10 minutes (429). No admin credential set up yet -> 501."""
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
    admin_audit_mod.log_admin_event("admin_login_success", f"Admin signed in ({body.email}).", body.email)
    return {"token": session["token"], "email": session["email"], "expires_in": session["expires_in"]}


@app.get("/api/admin/me")
def admin_me(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Who the current admin session belongs to (for the /handrika
    pages to show "Signed in as ..."). 401 without a valid session
    or ADMIN_TOKEN."""
    require_admin(x_admin_token)
    email = admin_auth_mod.verify_admin_session(x_admin_token) if x_admin_token else None
    return {"email": email, "via": "session" if email else "token"}


@app.get("/api/admin/ai")
def get_ai_settings(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: whether the AI highlight provider is configured.
    The key itself is never returned."""
    require_admin(x_admin_token)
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
def update_ai_settings(body: AiSettingsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: store an AI provider key (0600 secret file, never
    returned by any GET). `api_key` is the primary provider key;
    `openrouter_api_key` is the free fallback key, used only when the
    primary fails. Without either, analysis still delivers the
    transcript and picks clips with the on-device rule."""
    require_admin(x_admin_token)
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
    admin_audit_mod.log_admin_event("ai_keys_saved", f"AI provider key saved ({' + '.join(which)}; values never logged).", _admin_email(x_admin_token))
    return {"detail": "AI provider key saved.", "configured": True}


# --- Custom AI providers (admin-managed, OpenAI-compatible) ------------
# Any key + model + base URL the admin adds from /handrika/ai. Keys
# live in a 0600 secret file and are never returned by any GET. The
# chain tries them in priority order after OpenRouter and before the
# local rule picker; each is tried once — a failure moves on.

@app.get("/api/admin/ai/custom")
def list_custom_providers(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: the custom providers in chain order. No keys —
    the list view only says whether a key is stored."""
    require_admin(x_admin_token)
    return {"providers": [custom_ai_mod.public_view(p) for p in custom_ai_mod.load_providers()]}


@app.post("/api/admin/ai/custom", status_code=201)
def add_custom_provider(body: CustomProviderCreate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: add a custom provider. A duplicate name is a 409;
    a bad URL/model/key is a 422. Saving does not test the provider
    — use the test endpoint to check it answers."""
    require_admin(x_admin_token)
    if custom_ai_mod.find_by_name(body.name) is not None:
        raise HTTPException(status_code=409, detail=f"A custom provider named '{body.name.strip()}' already exists.")
    try:
        provider = custom_ai_mod.add_provider(body.name, body.base_url, body.model, body.api_key, body.enabled)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("custom_provider_added", f"Custom AI provider '{body.name}' added (model {body.model}).", _admin_email(x_admin_token))
    return {"provider": custom_ai_mod.public_view(provider)}


@app.patch("/api/admin/ai/custom/{provider_id}")
def update_custom_provider(provider_id: str, body: CustomProviderUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: rename, re-point, change the model, replace the
    key, or enable/disable a custom provider. `api_key: None` keeps
    the stored key."""
    require_admin(x_admin_token)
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
    admin_audit_mod.log_admin_event("custom_provider_updated", f"Custom AI provider '{existing.get('name')}' updated ({', '.join(sorted(patch))}).", _admin_email(x_admin_token))
    return {"provider": custom_ai_mod.public_view(updated)}


@app.delete("/api/admin/ai/custom/{provider_id}")
def delete_custom_provider(provider_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: delete a custom provider and its stored key."""
    require_admin(x_admin_token)
    if not custom_ai_mod.delete_provider(provider_id):
        raise HTTPException(status_code=404, detail="Custom provider not found.")
    admin_audit_mod.log_admin_event("custom_provider_deleted", f"Custom AI provider {provider_id} deleted (stored key removed).", _admin_email(x_admin_token))
    return {"detail": "Custom provider deleted."}


@app.post("/api/admin/ai/custom/reorder")
def reorder_custom_providers(body: CustomProviderReorder, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: set the chain order. The body must list every
    provider id exactly once, in the order they should be tried."""
    require_admin(x_admin_token)
    try:
        ordered = custom_ai_mod.reorder_providers(body.ids)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("custom_providers_reordered", f"Custom AI provider chain reordered ({len(body.ids)} providers).", _admin_email(x_admin_token))
    return {"providers": [custom_ai_mod.public_view(p) for p in ordered]}


@app.post("/api/admin/ai/custom/{provider_id}/test")
def test_custom_provider(provider_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: send a tiny live request to one custom provider
    with its stored key and report honestly whether it answered.
    The result is stored on the provider record (last tested)."""
    require_admin(x_admin_token)
    if custom_ai_mod.get_provider(provider_id) is None:
        raise HTTPException(status_code=404, detail="Custom provider not found.")
    result = custom_ai_mod.test_provider(provider_id)
    admin_audit_mod.log_admin_event("custom_provider_tested", f"Custom AI provider {provider_id} tested (ok={result.get('ok')}).", _admin_email(x_admin_token))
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
def get_turnstile_settings(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: whether Turnstile is configured, whether each
    key is set, and whether the admin switch is on. Values are
    never returned."""
    require_admin(x_admin_token)
    return {
        "configured": turnstile_mod.configured(),
        "enabled": turnstile_mod.is_enabled(),
        "site_key_set": turnstile_mod.get_site_key() is not None,
        "secret_set": turnstile_mod.get_secret_key() is not None,
    }


@app.patch("/api/admin/security/turnstile")
def update_turnstile_settings(body: TurnstileSettingsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: save the Turnstile site key and/or secret key,
    and/or flip the on/off switch. The secret is stored in a 0600
    file and never returned. The bot check only runs once BOTH keys
    are set AND the switch is on."""
    require_admin(x_admin_token)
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
    admin_audit_mod.log_admin_event("turnstile_updated", f"Turnstile settings saved ({'; '.join(parts)}).", _admin_email(x_admin_token))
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
def admin_storage_status(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Which storage backend is active. R2 reports "not configured"
    until real R2 credentials exist — nothing is faked here."""
    require_admin(x_admin_token)
    return storage_mod.storage_status()


@app.post("/api/admin/storage/sweep")
def admin_storage_sweep(
    dry_run: bool = False,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    """Run the expired-retention sweeper now (admin only). With
    ?dry_run=true it reports what WOULD be deleted and deletes
    nothing. Real runs audit one row per deleted project (actor
    "system") in the admin audit log."""
    require_admin(x_admin_token)
    result = storage_sweep_mod.sweep(dry_run=dry_run)
    admin_audit_mod.log_admin_event(
        "storage_sweep_run",
        f"Admin ran the storage sweep (dry_run={dry_run}): "
        f"{len(result['deleted'])} deleted, {len(result['would_delete'])} would delete, "
        f"{result['bytes_freed']} bytes freed, {len(result['errors'])} errors.",
        _admin_email(x_admin_token),
    )
    return result


@app.get("/api/admin/storage/overview")
def admin_storage_overview(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Live system-wide storage overview (admin only, read-only).

    Totals + per-user rows are computed live from disk on every call
    (see admin_storage) — never cached, never stored. The sweeper
    settings and last-sweep info come from the existing sweep module
    and audit log. No audit row is written: reading is not a
    mutation.
    """
    require_admin(x_admin_token)
    return admin_storage_mod.storage_overview()


@app.get("/api/admin/storage/settings")
def admin_storage_settings_get(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Sweeper settings: enabled + sweep interval in hours."""
    require_admin(x_admin_token)
    return storage_sweep_mod.get_settings()


@app.patch("/api/admin/storage/settings")
def admin_storage_settings_update(
    body: dict,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    """Update sweeper settings (interval_hours 1–168, enabled bool).
    Takes effect on the next sweep cycle — no server restart."""
    require_admin(x_admin_token)
    try:
        updated = storage_sweep_mod.update_settings(body or {})
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "storage_sweep_settings",
        f"Sweeper settings updated: enabled={updated['enabled']}, "
        f"interval_hours={updated['interval_hours']}.",
        _admin_email(x_admin_token),
    )
    return updated


@app.get("/api/admin/queue")
def admin_queue_status(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Live in-memory queue state: pending + active jobs, capacity."""
    require_admin(x_admin_token)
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
        return supabase_auth_mod.sign_in(body.email, body.password)
    except supabase_auth_mod.SupabaseAuthError as e:
        anticheat_mod.record_event(
            "failed_login", anticheat_mod.email_key(body.email), "Failed login attempt")
        anticheat_mod.record_event(
            "failed_login", anticheat_mod.ip_key(rate_limits_mod.client_ip(request)),
            f"Failed login for {body.email}")
        raise HTTPException(status_code=e.status, detail=e.detail) from e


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
def admin_get_auth_methods(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> AuthMethodsResponse:
    require_admin(x_admin_token)
    return AuthMethodsResponse(**auth_methods_mod.load_methods())


@app.patch("/api/admin/auth-methods", response_model=AuthMethodsResponse)
def admin_update_auth_methods(body: AuthMethodsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> AuthMethodsResponse:
    require_admin(x_admin_token)
    result = AuthMethodsResponse(**auth_methods_mod.update_methods(body.email_verification_enabled, body.pin_enabled, body.google_login_enabled))
    changed = {k: v for k, v in {"email_verification": body.email_verification_enabled, "pin": body.pin_enabled, "google_login": body.google_login_enabled}.items() if v is not None}
    admin_audit_mod.log_admin_event("auth_methods_updated", f"Auth methods updated ({', '.join(f'{k}={v}' for k, v in changed.items())}).", _admin_email(x_admin_token))
    return result


# --- Forgot password: 6-digit email code and/or 4-digit PIN --------------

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
                message = password_reset_mod.request_code(body.email)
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
def admin_clear_pin(body: PinClearRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> MessageResponse:
    """Admin: clear a user's PIN (e.g. they forgot it and email
    verification is off). The user then sets a new PIN in settings."""
    require_admin(x_admin_token)
    cleared = recovery_pin_mod.clear_pin(body.email)
    admin_audit_mod.log_admin_event("pin_cleared", f"Recovery PIN cleared for {body.email}." if cleared else f"PIN clear requested for {body.email} (no PIN was set).", _admin_email(x_admin_token))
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



@app.get("/api/referrals/me")
def referrals_me(
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    return referrals_mod.my_referrals(_identity_email(x_user_email, authorization))


@app.post("/api/referrals/apply")
def referrals_apply(
    body: ReferralApplyRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    authorization: str | None = Header(default=None),
) -> dict:
    referee = (body.referee_email or _identity_email(x_user_email, authorization)).strip().lower()
    device_id = body.device_id or x_device_id
    try:
        record = referrals_mod.apply_referral(body.code, referee, device_id)
    except ValueError as e:
        msg = str(e)
        if "cannot refer yourself" in msg or "same device" in msg:
            anticheat_mod.record_event(
                "referral_abuse", anticheat_mod.email_key(referee), msg[:200])
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {
        "detail": "Referral recorded. The reward is credited after this email is verified.",
        "record": {**record, "referee_email": referrals_mod.mask_email(record["referee_email"])},
    }


@app.get("/api/admin/referrals")
def admin_referrals(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    require_admin(x_admin_token)
    return referrals_mod.admin_overview()


@app.patch("/api/admin/referrals")
def admin_update_referrals(
    body: ReferralSettingsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    require_admin(x_admin_token)
    changed = body.model_dump(exclude_unset=True)
    result = referrals_mod.update_settings(changed)
    admin_audit_mod.log_admin_event("referral_settings_updated", f"Referral settings updated ({', '.join(f'{k}={v}' for k, v in changed.items())}).", _admin_email(x_admin_token))
    return result


@app.post("/api/admin/referrals/disable")
def admin_disable_referral(
    body: ReferralCodeAction, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    require_admin(x_admin_token)
    if not referrals_mod.set_code_disabled(body.code, True):
        raise HTTPException(status_code=404, detail=f"Unknown referral code: {body.code}.")
    admin_audit_mod.log_admin_event("referral_code_disabled", f"Referral code {body.code.strip().upper()} disabled.", _admin_email(x_admin_token))
    return {"detail": f"Referral code {body.code.strip().upper()} disabled."}


@app.post("/api/admin/referrals/enable")
def admin_enable_referral(
    body: ReferralCodeAction, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    require_admin(x_admin_token)
    if not referrals_mod.set_code_disabled(body.code, False):
        raise HTTPException(status_code=404, detail=f"Unknown referral code: {body.code}.")
    admin_audit_mod.log_admin_event("referral_code_enabled", f"Referral code {body.code.strip().upper()} enabled.", _admin_email(x_admin_token))
    return {"detail": f"Referral code {body.code.strip().upper()} enabled."}


@app.post("/api/admin/referrals/upgrade-bonus")
def admin_upgrade_bonus(
    body: UpgradeBonusRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    """Pay the upgrade bonus manually (test hook). In Phase 6 the
    payment webhook calls the same apply_upgrade_bonus() function."""
    require_admin(x_admin_token)
    paid = referrals_mod.apply_upgrade_bonus(body.referee_email, actor=_admin_email(x_admin_token))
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
def admin_devices(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    require_admin(x_admin_token)
    return devices_mod.admin_overview()


@app.post("/api/admin/devices/{user_id}/unbind")
def admin_unbind_device(
    user_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    require_admin(x_admin_token)
    try:
        result = devices_mod.admin_unbind(user_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"detail": f"Unbound {len(result['unbound_devices'])} device(s) for {result['user_email']}.", **result}


@app.get("/api/admin/smtp")
def admin_get_smtp(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    require_admin(x_admin_token)
    return email_mod.smtp_settings()  # never includes the password


@app.patch("/api/admin/smtp")
def admin_update_smtp(body: SmtpSettingsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    require_admin(x_admin_token)
    result = email_mod.update_smtp_settings(body.smtp_host, body.smtp_port, body.smtp_from, body.smtp_use_tls, body.smtp_user, body.smtp_password)
    changed = [name for name, val in (("host", body.smtp_host), ("port", body.smtp_port), ("from", body.smtp_from), ("use_tls", body.smtp_use_tls), ("user", body.smtp_user)) if val is not None]
    if body.smtp_password:
        changed.append("password replaced")
    # Password value never logged.
    admin_audit_mod.log_admin_event("smtp_updated", f"SMTP settings updated ({', '.join(changed) or 'nothing'}).", _admin_email(x_admin_token))
    return result


# --- Rate limits: admin-configurable, whole API (see rate_limits.py) -----

@app.get("/api/admin/rate-limits")
def admin_get_rate_limits(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Every rule with its limit / window / lock / enabled flag and the
    per-plan general limits. Changes take effect on the next request."""
    require_admin(x_admin_token)
    return rate_limits_mod.public_config(rate_limits_mod.load_config())


@app.patch("/api/admin/rate-limits")
def admin_update_rate_limits(
    body: RateLimitsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    """Change limits, windows, locks or enable/disable per rule, e.g.
    {"rules": {"login": {"limit": 3}}} or
    {"rules": {"general": {"per_plan": {"creator": 150}}}}.
    Unknown rule / plan / non-positive limit -> 422."""
    require_admin(x_admin_token)
    try:
        config = rate_limits_mod.update_rules(body)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    logger.info("Admin updated rate limits")
    admin_audit_mod.log_admin_event("rate_limits_updated", f"Rate limits updated ({', '.join(sorted((body.rules or {}).keys())) or 'no rules'}).", _admin_email(x_admin_token))
    return rate_limits_mod.public_config(config)


@app.post("/api/admin/rate-limits/reset")
def admin_reset_rate_limits(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Clear every in-memory counter + lock (ops/test hook). Saved
    limits are untouched — only the live buckets reset."""
    require_admin(x_admin_token)
    result = rate_limits_mod.reset_buckets()
    admin_audit_mod.log_admin_event("rate_limits_reset", "All rate-limit counters + locks cleared (saved limits untouched).", _admin_email(x_admin_token))
    return result


# --- Maintenance mode: admin switch + auto-update hooks (see maintenance.py) ---

@app.get("/api/maintenance/status")
def maintenance_status() -> dict:
    """Public: is the app in maintenance, and what message to show.
    Never blocked by maintenance itself (the frontend reads this to
    decide whether to show the maintenance page)."""
    return maintenance_mod.public_status()


@app.get("/api/admin/maintenance", response_model=MaintenanceSettings)
def admin_get_maintenance(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> MaintenanceSettings:
    """Full state, including the auto-disable deadline."""
    require_admin(x_admin_token)
    return maintenance_mod.load_state()


@app.patch("/api/admin/maintenance", response_model=MaintenanceSettings)
def admin_update_maintenance(
    body: MaintenanceUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> MaintenanceSettings:
    """Turn maintenance ON/OFF, change the message, allowed IPs or
    retry time. Enabling (re)arms the 30-minute safety timeout, so a
    crashed update can never leave the app stuck in maintenance."""
    require_admin(x_admin_token)
    result = maintenance_mod.update_state(body)
    changed = ", ".join(sorted(body.model_dump(exclude_unset=True))) or "no fields"
    admin_audit_mod.log_admin_event("maintenance_updated", f"Maintenance updated ({changed}).", _admin_email(x_admin_token))
    return result


@app.post("/api/admin/maintenance/begin-update", response_model=MaintenanceSettings)
def admin_begin_update(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> MaintenanceSettings:
    """Auto-update hook, step 1: maintenance ON (with the update
    message + 30-minute safety timeout) BEFORE any code is touched."""
    require_admin(x_admin_token)
    logger.info("Maintenance ON for automated update")
    result = maintenance_mod.begin_update()
    admin_audit_mod.log_admin_event("maintenance_update_begun", "Maintenance ON for automated update (30-minute safety timeout armed).", _admin_email(x_admin_token))
    return result


@app.post("/api/admin/maintenance/end-update", response_model=MaintenanceSettings)
def admin_end_update(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> MaintenanceSettings:
    """Auto-update hook, step 2: maintenance OFF after a successful
    deploy + health check. The app is back to normal."""
    require_admin(x_admin_token)
    logger.info("Maintenance OFF — update complete")
    result = maintenance_mod.end_update()
    admin_audit_mod.log_admin_event("maintenance_update_ended", "Maintenance OFF — update complete.", _admin_email(x_admin_token))
    return result


# --- Emergency lockdown + intrusion alarm (see emergency.py) -----------

@app.get("/api/emergency/status")
def emergency_status() -> dict:
    """Public: is the app in emergency lockdown, why, and how many jobs
    are paused. Never blocked by lockdown itself — the frontend polls
    this to show the red banner."""
    return emergency_mod.public_status(paused_jobs=progress_mod.paused_job_count())


@app.get("/api/admin/emergency", response_model=EmergencySettings)
def admin_get_emergency(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Full lockdown state + recent security events (admin only)."""
    require_admin(x_admin_token)
    state = emergency_mod.load_state()
    return {**state.model_dump(), "events": emergency_mod.list_events(20),
            "paused_jobs": progress_mod.paused_job_count()}


@app.patch("/api/admin/emergency", response_model=EmergencySettings)
def admin_update_emergency(
    body: EmergencyUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> EmergencySettings:
    """Change which triggers auto-engage lockdown (per trigger type)."""
    require_admin(x_admin_token)
    state = emergency_mod.load_state()
    if body.auto_lockdown is not None:
        unknown = sorted(set(body.auto_lockdown) - set(emergency_mod.TRIGGERS))
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown trigger(s): {', '.join(unknown)}.")
        state.auto_lockdown.update(body.auto_lockdown)
    if body.reason is not None:
        state.reason = body.reason
    emergency_mod.save_state(state)
    changed = []
    if body.auto_lockdown is not None:
        changed.append("auto_lockdown=" + ",".join(sorted(body.auto_lockdown)))
    if body.reason is not None:
        changed.append(f"reason={body.reason}")
    admin_audit_mod.log_admin_event("emergency_settings_updated", f"Emergency settings updated ({'; '.join(changed) or 'no fields'}).", _admin_email(x_admin_token))
    return state


@app.post("/api/admin/emergency/lockdown", response_model=EmergencySettings)
def admin_engage_lockdown(
    body: LockdownRequest | None = None,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> EmergencySettings:
    """Manual lockdown: pause everything NOW. Jobs freeze where they
    are; unlock resumes them exactly. Nothing is lost."""
    require_admin(x_admin_token)
    state = emergency_mod.engage_lockdown(
        (body.reason if body else None) or "Manual lockdown by admin", "admin")
    logger.warning("Emergency lockdown ENGAGED by admin")
    return state


@app.post("/api/admin/emergency/unlock", response_model=EmergencySettings)
def admin_release_lockdown(
    request: Request, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> EmergencySettings:
    """Release lockdown: every paused job resumes where it stopped.

    Unlocking TRUSTS this device/IP: the unlocking IP is recorded in
    known_admin_ips (via note_admin_ip — the middleware already does
    this for every valid /api/admin/* call, and it is re-asserted here
    so the unlock path itself guarantees it, even for an IP never seen
    before). The admin page shows the newly trusted IP afterwards."""
    require_admin(x_admin_token)
    ip = rate_limits_mod.client_ip(request)
    emergency_mod.note_admin_ip(ip)
    state = emergency_mod.disengage_lockdown()
    trusted = ip in emergency_mod.load_state().known_admin_ips
    detail = "Lockdown released by admin."
    if trusted:
        detail += f" Unlocking IP {ip} is a known admin IP."
    admin_audit_mod.log_admin_event("emergency_unlocked", detail, _admin_email(x_admin_token))
    logger.warning("Emergency lockdown released by admin")
    return state


@app.delete("/api/admin/emergency/known-ips/{ip}")
def admin_delete_known_ip(ip: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Remove one IP from the known-admin-IP list (a lost device, a
    stale address, or an IP that should no longer be trusted). The
    next valid admin credential from that IP is treated as new again
    (and locks down when the new_admin_ip trigger is ON). 404 when
    the IP is not in the list."""
    require_admin(x_admin_token)
    if not emergency_mod.remove_known_admin_ip(ip):
        raise HTTPException(status_code=404, detail=f"IP {ip} is not a known admin IP.")
    admin_audit_mod.log_admin_event(
        "emergency_known_ip_removed", f"Known admin IP removed: {ip}.", _admin_email(x_admin_token))
    return {"detail": f"Removed known admin IP {ip}.",
            "known_admin_ips": emergency_mod.load_state().known_admin_ips}


@app.get("/api/admin/emergency/events")
def admin_emergency_events(
    limit: int = 100, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")
) -> dict:
    """Security event log, newest first (admin only)."""
    require_admin(x_admin_token)
    return {"events": emergency_mod.list_events(limit)}


# --- Out-of-band webhook alerts (see alerts.py) --------------------------

@app.get("/api/admin/alerts")
def admin_get_alerts(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: whether a webhook URL is configured, whether
    alerts are switched on, and a host-only hint of the receiver.
    The URL itself is never returned."""
    require_admin(x_admin_token)
    return alerts_mod.status()


@app.patch("/api/admin/alerts")
def admin_update_alerts(body: alerts_mod.AlertsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: save the webhook URL and/or flip the on/off
    switch. An empty webhook_url clears the stored URL. The URL is
    stored in a 0600 file and never returned or logged."""
    require_admin(x_admin_token)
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
    admin_audit_mod.log_admin_event("alerts_updated", f"Webhook alert settings saved ({'; '.join(parts)}).", _admin_email(x_admin_token))
    return {"detail": "Webhook alert settings saved.", **alerts_mod.status()}


@app.post("/api/admin/alerts/test")
def admin_test_alerts(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin-only: send ONE test ping to the configured webhook URL
    and report the honest delivery status (delivered / failed +
    HTTP status). 409 when no URL is configured or alerts are off."""
    require_admin(x_admin_token)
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
def admin_list_pages(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Every custom page, including hidden ones (admin only)."""
    require_admin(x_admin_token)
    return {"pages": pages_mod.list_pages()}


@app.post("/api/admin/pages", status_code=201)
def admin_create_page(body: pages_mod.CustomPageCreate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Create a custom page. Duplicate slug -> 409, bad slug/title/
    content or a reserved slug -> 422."""
    require_admin(x_admin_token)
    try:
        page = pages_mod.create_page(body.slug, body.title, body.content, body.visible)
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("page_created", f"Custom page '{body.slug}' created (visible={body.visible}).", _admin_email(x_admin_token))
    return page


@app.patch("/api/admin/pages/{slug}")
def admin_update_page(slug: str, body: pages_mod.CustomPageUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Edit a custom page (title, content and/or visibility)."""
    require_admin(x_admin_token)
    try:
        page = pages_mod.update_page(slug, body.title, body.content, body.visible)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("page_updated", f"Custom page '{slug}' updated.", _admin_email(x_admin_token))
    return page


@app.delete("/api/admin/pages/{slug}")
def admin_delete_page(slug: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    require_admin(x_admin_token)
    try:
        pages_mod.delete_page(slug)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    admin_audit_mod.log_admin_event("page_deleted", f"Custom page '{slug}' deleted.", _admin_email(x_admin_token))
    return {"detail": f"Page '{slug}' deleted."}


# --- Anti-cheat (see anticheat.py) ---------------------------------------
# Scores are heuristics for human review, never verdicts. The admin
# summary says so on the page itself; blocks are temporary (1 hour)
# and reversible from the admin panel.

@app.get("/api/admin/anticheat")
def admin_anticheat_summary(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Totals, flagged identities, active blocks, recent events."""
    require_admin(x_admin_token)
    return anticheat_mod.admin_summary()


@app.get("/api/admin/anticheat/events")
def admin_anticheat_events(limit: int = 50, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Anti-cheat event log, newest first (default 50, max 200)."""
    require_admin(x_admin_token)
    return {"events": anticheat_mod.list_events(limit)}


@app.post("/api/admin/anticheat/unblock")
def admin_anticheat_unblock(body: anticheat_mod.UnblockRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Lift a temporary auto-block. The score and flags stay as
    history — only the block itself is cleared."""
    require_admin(x_admin_token)
    if not anticheat_mod.unblock(body.identity):
        raise HTTPException(status_code=404, detail=f"No anti-cheat record for '{body.identity}'.")
    admin_audit_mod.log_admin_event("anticheat_unblocked", f"Anti-cheat block lifted for {body.identity} (score/flags kept as history).", _admin_email(x_admin_token))
    return {"detail": f"Unblocked {body.identity}."}


@app.get("/api/admin/anticheat/settings")
def admin_anticheat_settings(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """The auto-ban threshold: how many temporary blocks an email
    identity gets before it auto-bans (default 3)."""
    require_admin(x_admin_token)
    return {"auto_ban_after_blocks": anticheat_mod.get_auto_ban_threshold(),
            "min": anticheat_mod.MIN_AUTO_BAN_AFTER_BLOCKS,
            "max": anticheat_mod.MAX_AUTO_BAN_AFTER_BLOCKS}


@app.put("/api/admin/anticheat/settings")
def admin_anticheat_update_settings(body: AutoBanSettingsUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Set the auto-ban threshold (1–10; anything else is a 422 from
    the model). Audit-logged. Takes effect immediately for the next
    temporary block — blocks already counted are not re-scored."""
    require_admin(x_admin_token)
    try:
        value = anticheat_mod.set_auto_ban_threshold(body.auto_ban_after_blocks)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("anticheat_auto_ban_threshold", f"Auto-ban threshold set to {value} temporary blocks.", _admin_email(x_admin_token))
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
    }


@app.get("/api/me/storage")
def my_storage(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's storage usage against their plan limit
    (server-side, real on-disk bytes — see storage_usage). The
    dashboard meter reads this; the frontend never computes usage
    or a limit itself."""
    plan = _effective_plan(user_email)
    return storage_usage_mod.compute_usage(user_email, plan)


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
def admin_list_credits(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """All users' credit balances (admin only)."""
    require_admin(x_admin_token)
    return {"balances": credits_mod.list_balances()}


@app.get("/api/admin/credits/{email}")
def admin_get_credits(email: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """One user's balance + ledger (admin only)."""
    require_admin(x_admin_token)
    return {
        "balance": credits_mod.get_balance(email),
        "ledger": credits_mod.get_ledger(email),
    }


@app.post("/api/admin/credits/grant")
def admin_grant_credits(body: CreditsGrantRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin top-up (audit-logged). The granted minutes/clips never
    reset at the monthly boundary."""
    require_admin(x_admin_token)
    try:
        return credits_mod.grant(body.email, body.minutes, body.clips, reason=body.reason, admin_email="admin")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/admin/credits/adjust")
def admin_adjust_credits(body: CreditsAdjustRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin adjust of the granted bucket only (audit-logged). Plan
    quota is never touched; the balance never goes below zero."""
    require_admin(x_admin_token)
    try:
        return credits_mod.adjust_grant(body.email, body.minutes_delta, body.clips_delta, reason=body.reason, admin_email="admin")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/users")
def admin_users_list(limit: int = 50, offset: int = 0, search: str | None = None, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin users dashboard (read-only): every real user from the
    Supabase Admin API joined with plan / status / storage / credits.
    Server-side pagination (limit/offset) + email search. Unconfigured
    auth -> 501; bad admin token -> 401 (require_admin)."""
    require_admin(x_admin_token)
    try:
        return admin_users_mod.list_users(search=search, limit=limit, offset=offset)
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


@app.get("/api/admin/subscriptions")
def admin_list_subscriptions(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """All users' plans (admin only)."""
    require_admin(x_admin_token)
    return {"subscriptions": subscriptions_mod.list_subscriptions()}


@app.post("/api/admin/users/{email}/plan")
def admin_set_user_plan(email: str, body: SetUserPlanRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin sets a user's plan (audit-logged). The admin panel also
    uses this after a verified payment outside the webhooks."""
    require_admin(x_admin_token)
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
def admin_cancel_user_plan(email: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin cancels a user's paid plan back to free Starter."""
    require_admin(x_admin_token)
    result = subscriptions_mod.cancel_to_free(email)
    notifications_mod.notify_user(
        email, "plan", "Your plan changed to Starter",
        "Your paid plan was cancelled — you are back on the free Starter plan.",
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
def admin_ban_user(email: str, body: BanUserRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Ban a user. The reason is REQUIRED (missing/blank -> 422 via
    the model + the strip check). Banning an unknown email -> 404.
    Writes the ban store + an audit row."""
    require_admin(x_admin_token)
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=422, detail="A valid user email is required.")
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail="A ban reason is required.")
    if not _user_exists(email):
        raise HTTPException(status_code=404, detail=f"No user with email '{email}'.")
    entry = user_bans_mod.ban_user(email, reason, banned_by=_admin_email(x_admin_token))
    admin_audit_mod.log_admin_event("user_banned", f"Banned {email} — reason: {reason}", _admin_email(x_admin_token))
    return {"email": email, "banned": True, "reason": entry["reason"],
            "banned_at": entry["banned_at"], "banned_by": entry["banned_by"]}


@app.post("/api/admin/users/{email}/unban")
def admin_unban_user(email: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Lift a ban. Unbanning a user who is not banned -> 404 (a clear
    'nothing to lift' answer, not a silent no-op). Writes an audit
    row; the account works again immediately (login + API calls)."""
    require_admin(x_admin_token)
    email = (email or "").strip().lower()
    if not user_bans_mod.unban_user(email):
        raise HTTPException(status_code=404, detail=f"No ban to lift for '{email}' — the user is not banned.")
    admin_audit_mod.log_admin_event("user_unbanned", f"Unbanned {email}.", _admin_email(x_admin_token))
    return {"email": email, "banned": False, "detail": f"Unbanned {email}."}


@app.get("/api/admin/payments/gateways")
def admin_list_gateways(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> list[dict]:
    """Gateway config status (admin only). Key values are never
    returned — configured is a boolean per field."""
    require_admin(x_admin_token)
    return payments_mod.list_gateways()


@app.get("/api/admin/payments/balances")
def admin_gateway_balances(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Real gateway balances (admin only, server-side). Each row is
    {gateway, name, status, balance, currency, note}: "ok" carries
    the balance exactly as the gateway returned it; "not_supported"
    means the gateway has no balance API (never a number);
    "not_configured" means no keys are saved; "error" carries the
    gateway's own message. Read-only — no audit row is written."""
    require_admin(x_admin_token)
    return {"balances": payments_mod.get_gateway_balances()}


@app.get("/api/admin/payments/priority")
def admin_get_gateway_priority(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """The gateway fallback priority order (admin only)."""
    require_admin(x_admin_token)
    return {"order": payments_mod.get_gateway_priority(),
            "default": list(payments_mod.DEFAULT_GATEWAY_PRIORITY)}


@app.put("/api/admin/payments/priority")
def admin_set_gateway_priority(body: GatewayPriorityUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Save the gateway fallback priority (admin only). Must list
    every gateway exactly once. Audit-logged."""
    require_admin(x_admin_token)
    try:
        order = payments_mod.set_gateway_priority(body.order)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"ok": True, "order": order}


@app.patch("/api/admin/payments/gateways/{gateway}")
def admin_set_gateway_keys(gateway: str, body: GatewayKeysUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin saves gateway keys (write-only, 0600, audit-logged).
    Only the fields for that gateway are accepted; a key value is
    never returned by any endpoint."""
    require_admin(x_admin_token)
    if gateway not in payments_mod.GATEWAYS:
        raise HTTPException(status_code=404, detail=f"Unknown gateway: {gateway}.")
    fields = [f for f, _ in payments_mod.GATEWAY_KEY_FIELDS.get(gateway, [])] \
        + list(payments_mod.GATEWAY_OPTIONAL_FIELDS.get(gateway, []))
    keys = {f: v for f, v in body.model_dump().items() if f in fields and v is not None}
    if not keys:
        raise HTTPException(status_code=422, detail=f"No {payments_mod.GATEWAYS[gateway]['name']} key fields were provided.")
    try:
        payments_mod.set_gateway_keys(gateway, keys)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"ok": True, "gateway": gateway, "configured": payments_mod.gateway_configured(gateway)}


@app.get("/api/admin/payments/orders")
def admin_list_orders(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """All payment orders (admin only)."""
    require_admin(x_admin_token)
    return {"orders": [payments_mod._public_order(o) for o in payments_mod.list_orders()]}


@app.get("/api/admin/payments/orders/{order_id}")
def admin_get_order(order_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """One payment order (admin only)."""
    require_admin(x_admin_token)
    order = payments_mod.get_order(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail=f"Unknown order: {order_id}.")
    return payments_mod._public_order(order)


@app.post("/api/admin/payments/orders/{order_id}/refund")
def admin_refund_order(order_id: str, body: RefundRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Refund a paid order, admin-only, server-side. The refund goes
    through the gateway's own API for the STORED order amount; on
    success the order becomes 'refunded' and the buyer's plan is
    reversed to free Starter (only when they still hold the plan
    this order bought). Idempotent — refunding an already-refunded
    order returns the existing refund. 422 for an unpaid order,
    502 when the gateway refuses."""
    require_admin(x_admin_token)
    # The admin email for the audit log: the session token carries
    # it; a raw ADMIN_TOKEN has no email, so it logs as "admin".
    admin_email = admin_auth_mod.verify_admin_session(x_admin_token) or "admin"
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
            + " Your plan is back to free Starter.",
            "/dashboard/upgrade")
        notifications_mod.notify_admin(
            "refund", "Refund issued",
            f"Order {order_id} ({buyer}, {plan.name}) was refunded in full"
            + (f" — reason: {body.reason}." if body.reason else "."),
            "/handrika/payments")
    return {"ok": True, "order": payments_mod._public_order(order), "refunded": refunded}


@app.get("/api/admin/payments/audit")
def admin_payments_audit(limit: int = 100, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Payment audit log, newest first (admin only): order created,
    webhook received/verified/rejected, signature results, amount
    checks, activations, duplicates, expiry refusals, refunds."""
    require_admin(x_admin_token)
    return {"events": payments_mod.list_audit(limit)}


@app.get("/api/admin/audit")
def admin_audit_log(limit: int = 100, source: str | None = None, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Combined audit log, newest first (admin only): every admin
    action (admin_audit.log) plus the payment, credit, country,
    device and security-event logs. Read-only — there is no endpoint
    that edits or deletes audit entries. ``source`` filters to one
    log (admin/payments/credits/country/devices/security); ``limit``
    caps at 200."""
    require_admin(x_admin_token)
    return {"events": admin_audit_mod.list_combined(limit, source)}


@app.get("/api/admin/flags")
def admin_list_flags(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Feature flags (admin only)."""
    require_admin(x_admin_token)
    return {"flags": flags_mod.all_flags()}


@app.patch("/api/admin/flags")
def admin_set_flags(body: FlagsUpdateRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Flip feature flags (admin only). A snapshot of the previous
    settings is taken first, so rollback can restore them."""
    require_admin(x_admin_token)
    versions_mod.snapshot("Before feature flag change")
    try:
        result = {"flags": flags_mod.set_flags(body.flags)}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("flags_updated", f"Feature flags updated ({', '.join(f'{k}={v}' for k, v in body.flags.items())}).", _admin_email(x_admin_token))
    return result


@app.get("/api/admin/versions")
def admin_list_versions(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Version history: builds + settings snapshots (admin only)."""
    require_admin(x_admin_token)
    return {"entries": versions_mod.list_entries(50)}


@app.post("/api/admin/versions/{snapshot_id}/rollback")
def admin_rollback(snapshot_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Restore a settings snapshot (plans + flags only). This NEVER
    touches user data — no credits, subscriptions, payments,
    projects, clips or accounts are changed. The response says so
    explicitly."""
    require_admin(x_admin_token)
    try:
        result = versions_mod.rollback(snapshot_id)
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("version_rollback", f"Settings rolled back to snapshot {snapshot_id} ({', '.join(result.get('restored') or []) or 'nothing'} restored; user data untouched).", _admin_email(x_admin_token))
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
def admin_list_notifications(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """The admin inbox (admin only) — everything addressed to
    "admin", newest first, plus delivery status (email_status)."""
    require_admin(x_admin_token)
    return {"notifications": notifications_mod.list_for("admin")}


@app.post("/api/admin/notifications/{notification_id}/read")
def admin_read_notification(notification_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Mark one admin-inbox notification read (admin only)."""
    require_admin(x_admin_token)
    if not notifications_mod.mark_read(notification_id, "admin"):
        raise HTTPException(status_code=404, detail="Notification not found.")
    return {"ok": True}


@app.post("/api/admin/notifications/read-all")
def admin_read_all_notifications(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Mark all admin-inbox notifications read (admin only)."""
    require_admin(x_admin_token)
    return {"ok": True, "marked_read": notifications_mod.mark_all_read("admin")}


@app.post("/api/admin/notifications/broadcast")
def admin_broadcast_notifications(body: NotificationBroadcastRequest, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin broadcasts an announcement to "all" | "paid" | "free" |
    one email address. Fans out into one notification row per
    recipient (each user gets their own read state). The response
    reports the recipients and how many emails were actually sent
    vs skipped (no SMTP) — never claims a send that did not happen."""
    require_admin(x_admin_token)
    try:
        result = notifications_mod.broadcast(
            body.audience, body.type, body.title, body.body, body.link)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event("notifications_broadcast", f"Broadcast '{body.title}' to '{body.audience}' ({result.get('recipients', '?')} recipients, {result.get('emails_sent', 0)} emails sent).", _admin_email(x_admin_token))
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
def admin_list_beta_features(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin view: every feature with both rollout percents plus
    how many users each tier currently includes (estimated from the
    known accounts)."""
    require_admin(x_admin_token)
    features = []
    for feature in beta_mod.list_features():
        row = beta_mod._public(feature)
        row["recipients"] = beta_mod.recipient_counts(feature)
        features.append(row)
    return {"features": features}


@app.post("/api/admin/beta-features", status_code=201)
def admin_create_beta_feature(body: BetaFeatureCreate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin creates a beta feature. Enabling it (enabled=true)
    notifies the users who actually get it; a disabled feature
    notifies nobody."""
    require_admin(x_admin_token)
    try:
        feature = beta_mod.create_feature(
            body.name, description=body.description, enabled=body.enabled,
            free_rollout_percent=body.free_rollout_percent,
            paid_rollout_percent=body.paid_rollout_percent)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if feature["enabled"]:
        beta_mod.notify_recipients(feature)
    admin_audit_mod.log_admin_event("beta_feature_created", f"Beta feature '{body.name}' created (enabled={feature['enabled']}, free {body.free_rollout_percent}%, paid {body.paid_rollout_percent}%).", _admin_email(x_admin_token))
    return {"feature": beta_mod._public(feature)}


@app.patch("/api/admin/beta-features/{feature_id}")
def admin_update_beta_feature(feature_id: str, body: BetaFeatureUpdate, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin patches a beta feature (name, description, enabled,
    either rollout percent). Flipping disabled -> enabled notifies
    the users who get it."""
    require_admin(x_admin_token)
    try:
        updated = beta_mod.update_feature(feature_id, body.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=404, detail="Beta feature not found.")
    if body.enabled is True:
        beta_mod.notify_recipients(updated)
    admin_audit_mod.log_admin_event("beta_feature_updated", f"Beta feature {feature_id} updated ({', '.join(sorted(body.model_dump(exclude_none=True)))}).", _admin_email(x_admin_token))
    return {"feature": beta_mod._public(updated)}


@app.delete("/api/admin/beta-features/{feature_id}")
def admin_delete_beta_feature(feature_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin deletes a beta feature from the registry."""
    require_admin(x_admin_token)
    if not beta_mod.delete_feature(feature_id):
        raise HTTPException(status_code=404, detail="Beta feature not found.")
    admin_audit_mod.log_admin_event("beta_feature_deleted", f"Beta feature {feature_id} deleted.", _admin_email(x_admin_token))
    return {"ok": True}


@app.post("/api/admin/beta-features/{feature_id}/release")
def admin_release_beta_feature(feature_id: str, x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> dict:
    """Admin graduates a beta feature to ALL users: both rollout
    percents go to 100, status becomes "released" (the Beta badge
    comes off for everyone), and every user is notified about the
    release. One-way — there is no unrelease; disable the feature
    instead if it must be pulled."""
    require_admin(x_admin_token)
    released = beta_mod.release_to_all(feature_id)
    if released is None:
        raise HTTPException(status_code=404, detail="Beta feature not found.")
    admin_audit_mod.log_admin_event("beta_feature_released", f"Beta feature {feature_id} released to all users (both rollout percents 100%).", _admin_email(x_admin_token))
    return {"feature": released}
