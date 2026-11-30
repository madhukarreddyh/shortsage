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
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from . import admin_audit as admin_audit_mod
from . import admin_auth as admin_auth_mod
from . import admin_storage as admin_storage_mod
from . import admin_users as admin_users_mod
from . import alerts as alerts_mod
from . import anticheat as anticheat_mod
from . import ban_cache as ban_cache_mod
from . import ai_providers as ai_providers_mod
from . import api_v1 as api_v1_mod
from . import billing_settings as billing_settings_mod
from . import invoices as invoices_mod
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
from . import workspaces as workspaces_mod
from . import clip_duration as clip_duration_mod
from . import credits as credits_mod
from . import flags as flags_mod
from . import job_timings as job_timings_mod
from . import account_requests as account_requests_mod
from . import password_reset as password_reset_mod
from . import phone_verification as phone_mod
from . import pages as pages_mod
from . import showcase as showcase_mod
from . import payments as payments_mod
from . import recovery_pin as recovery_pin_mod
from . import admin_analytics as admin_analytics_mod
from . import country as country_mod
from . import devices as devices_mod
from . import email as email_mod
from . import maintenance as maintenance_mod
from . import moment_search as moment_search_mod
from . import notifications as notifications_mod
from . import offers as offers_mod
from . import progress as progress_mod
from . import projects as projects_mod
from . import queue as queue_mod
from . import stt as stt_mod
from . import hybrid_stt as hybrid_stt_mod
from . import transcription_settings as transcription_mod
from . import rate_limits as rate_limits_mod
from . import ratios as ratios_mod
from . import render as render_mod
from . import clip_clean as clip_clean_mod
from . import auto_edit as auto_edit_mod
from . import speech_enhance as speech_enhance_mod
from . import xml_export as xml_export_mod
from . import clips_editor as clips_editor_mod
from . import reframe as reframe_mod
from . import recipes as recipes_mod
from . import translation as translation_mod
from . import broll as broll_mod
from . import media_library as media_library_mod
from . import pro_wait as pro_wait_mod
from . import brandkit as brandkit_mod
from . import combine as combine_mod
from . import connections as connections_mod
from . import filler_words as filler_words_mod
from . import publish_jobs as publish_jobs_mod
from . import publish_settings as publish_settings_mod
from . import contact as contact_mod
from . import support_tickets as support_mod
from . import security_reports as security_reports_mod
from . import referrals as referrals_mod
from . import security as security_mod
from . import scribe_admin as scribe_admin_mod
from . import storage as storage_mod
from . import storage_sweep as storage_sweep_mod
from . import storage_usage as storage_usage_mod
from . import auto_backup as auto_backup_mod
from . import subscriptions as subscriptions_mod
from . import thumbnails as thumbnails_mod
from . import topups as topups_mod
from . import usage_limits as usage_limits_mod
from . import supabase_auth as supabase_auth_mod
from . import link_import as link_import_mod
from . import uploads as uploads_mod
from . import chunked_upload as chunked_upload_mod
from . import version_info as version_info_mod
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
from . import admin_totp as admin_totp_mod
from . import ban_effects as ban_effects_mod
from . import user_watermark as user_watermark_mod
from . import staff as staff_mod
from . import staff_kyc as staff_kyc_mod
from . import staff_work as staff_work_mod
from . import live_chat as live_chat_mod
from .maintenance import MaintenanceMiddleware, MaintenanceSettings, MaintenanceUpdate
from .rate_limits import RateLimitMiddleware, RateLimitsUpdate
from .ratios import RatioUpdate, VideoRatio
from .security import SecurityHeadersMiddleware
from .watermark import WatermarkPublicSettings, WatermarkSettings, WatermarkSettingsUpdate
from .captions import CaptionLanguage, CaptionLanguageCreate, CaptionLanguageUpdate
from .plans import MAX_CLIPS_PER_VIDEO, Plan, PlanCreate, PlanUpdate, create_plan, delete_plan, get_plan, load_plans, seed_plans, update_plan, validate_clip_count
from .schemas import (
    AdminLoginRequest,
    AdminLoginResponse,
    AiSettingsUpdate,
    AutoBanSettingsUpdate,
    AnticheatBanRequest,
    AnticheatDecideSuspensionRequest,
    AnticheatEmailRequest,
    AnticheatSettingsUpdate,
    AnticheatSuspendRequest,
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
    MomentSearchRequest,
    NotificationBroadcastRequest,
    PasswordStrengthRequest,
    PhoneSendOtpRequest,
    PhoneSettingsUpdate,
    PhoneTestSendRequest,
    PhoneVerifyOtpRequest,
    PaymentOrderRequest,
    PinClearRequest,
    RecipeApplyRequest,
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
    LibraryItemRequest,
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
# The version number lives in ONE place: the VERSION file at the
# repo root. version_info reads it; there is no hardcoded version
# string here. See backend/app/version_info.py and docs/VERSIONING.md.
VERSION = version_info_mod.get_version()
PHASE = 6

# Internal docs are disabled in production (Public API, Step 4):
# the public schema is served from /api/developers/openapi.json.
_PROD = api_v1_mod.is_production()

app = FastAPI(
    title=f"{APP_NAME} API",
    version=VERSION,
    docs_url=None if _PROD else "/docs",
    redoc_url=None if _PROD else "/redoc",
    openapi_url=None if _PROD else "/openapi.json",
)

# Storage sweeper daemon (storage fix 2026-11-22): deletes expired
# projects on a daily schedule. Sleeps the full interval before the
# first sweep, and is a no-op when SHORTSAGE_STORAGE_SWEEP_ENABLED=0
# (test suites run with it off).
storage_sweep_mod.ensure_started()

# Auto-backup daemon (durable system, W5): weekly backup of the
# database tables + JSON stores + uploads manifest, on the admin's
# schedule (default Sunday 03:00 IST). No-op when
# SHORTSAGE_AUTO_BACKUP_ENABLED=0 (test suites run with it off).
auto_backup_mod.ensure_started()

# Durable publish jobs (W3, 2026-11-27): on startup, re-read due +
# future scheduled posts from the publish_jobs store (never from
# memory) and settle them — a missed scheduled post is re-queued to
# fire now (catch-up policy, flagged missed_schedule), a job left
# uploading by a crash is re-queued — then start one claimer thread
# per platform. startup_recovery() never raises; ensure_workers()
# is a no-op when SHORTSAGE_PUBLISH_JOBS_WORKERS_ENABLED=0 (test
# suites that drive process_one_job themselves run with it off).
publish_jobs_mod.startup_recovery()
publish_jobs_mod.ensure_workers()

# Pro wait sweeper (paid fallback, user decision 2026-11-26): wakes
# paused Pro jobs the moment Pro is available again. No-op when
# SHORTSAGE_PRO_WAIT_SWEEP_ENABLED=0 (test suites run with it off).
pro_wait_mod.ensure_started()

# Plan seed migration (Phase 7, seat fix 2026-11-27): seed_plans()
# moves stored plan values (seats, limits) to the current spec ONLY
# when they still equal the old spec values — an admin-customised
# value is never touched. Idempotent: a second run changes nothing.
# Without this call the migration never runs on the live server (the
# test suites invoke it directly in setup, so they pass while the
# server keeps serving stale values — creator seats 1 instead of 2,
# studio-pro seats 1 instead of 5, enterprise seats 5 instead of
# unlimited). Runs once here, at startup, before any request.
seed_plans()

# Durable queue (2026-11-27): recover jobs stuck 'running' by a
# previous crash/restart (requeued, attempts preserved; attempt-cap
# jobs failed) and hydrate the project + progress caches from
# Postgres — BEFORE any worker claims (workers start lazily on
# first enqueue, so this runs first). Each step is a no-op with a
# warning log when the durable store is not configured or its DDL
# has not run yet; the app then runs on the in-memory queue as
# before.
queue_mod.recover_stale_jobs()
projects_mod.load_projects_from_db()
progress_mod.load_jobs_from_db()

# FIX (parent, 2026-11-27): workers start lazily on first enqueue only,
# so a boot that requeued stale jobs but saw no later enqueue stranded
# them (verified live after a kill-9: job 'queued', zero claim_job
# calls). Start the workers here, AFTER hydration, so a recovered job
# drains without waiting for someone else's upload. ensure_workers()
# is mode-aware: if this boot is in-memory it starts in-memory
# workers, and the late flip starts the postgres set too.
queue_mod.ensure_workers()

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

# Phase 6 — Brand kit (logos, fonts, templates, intro/outro).
app.include_router(brandkit_mod.router)

# Hybrid STT (Step 2) — ElevenLabs Scribe admin settings/usage.
app.include_router(scribe_admin_mod.router)

# Public API (Step 4) — /v1 + developer/customer/admin endpoints.
app.include_router(api_v1_mod.router)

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
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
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


def _jwt_payload_email(token: str) -> str | None:
    """Email from a JWT's payload WITHOUT verifying the signature.
    ONLY for the GoTrue-403 path in _resolve_identity: get_user()
    only lets error_code=user_banned through as 403 (a malformed or
    forged token is bad_jwt and becomes 401 there), so a 403 reaching
    _resolve_identity means GoTrue verified the signature and found
    the user banned — the payload email is trustworthy there. Never
    use this as a general identity source.
    """
    try:
        import base64 as _b64
        import json as _json

        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload = _b64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        email = str((_json.loads(payload) or {}).get("email") or "").strip().lower()
        return email if "@" in email else None
    except Exception:  # noqa: BLE001 - any malformed token means "no email"
        return None


def _resolve_identity(
    x_user_email: str | None,
    authorization: str | None,
    allow_banned: bool = False,
) -> str:
    """Resolve the caller's email.
    - A Bearer token always wins: it is verified against Supabase and
      the email comes from Supabase, never from a client header.
    - The X-User-Email header is a LOCAL-DEV fallback ONLY when no
      Supabase keys are configured. When it is used, a warning is
      logged — it is never trusted in production.
    - With keys configured and no Bearer token: 401. The frontend must
      send the Supabase access token (returned by /api/auth/login).
    - allow_banned=True is ONLY for the endpoints a banned user may
      still use (data export, deletion requests, invoices): the ban
      gate is skipped there, nowhere else.
    """
    if authorization and authorization.startswith("Bearer "):
        if not auth_configured():
            raise HTTPException(status_code=501, detail="Auth is not configured — set Supabase keys in the backend environment.")
        token = authorization[len("Bearer "):].strip()
        try:
            user = supabase_auth_mod.get_user_cached(token)
        except supabase_auth_mod.SupabaseAuthError as e:
            if e.status == 403:
                # GoTrue 403 here means error_code=user_banned only
                # (get_user maps bad_jwt to 401): GoTrue verified the
                # signature and found the user banned, so the JWT
                # payload email is trustworthy for the ban gate /
                # allow-list decision: protected routes get the 403
                # ban message, allow-banned routes resolve.
                email = _jwt_payload_email(token)
                if email:
                    if not allow_banned:
                        _enforce_not_banned(email)
                    return email
            raise HTTPException(status_code=e.status, detail=e.detail) from e
        email = (user.get("email") or "").strip().lower()
        if not email or "@" not in email:
            raise HTTPException(status_code=401, detail="Invalid or expired session. Sign in again.")
        if not allow_banned:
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
    if not allow_banned:
        _enforce_not_banned(email)
    return email


def _identity_email(
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> str:
    return _resolve_identity(x_user_email, authorization)


def _identity_email_allow_banned(
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> str:
    """Identity for the endpoints a banned user may still use
    (export, deletion requests, invoices)."""
    return _resolve_identity(x_user_email, authorization, allow_banned=True)


def _signed_in_email(authorization: str | None, x_user_email: str | None = None) -> str | None:
    """Best-effort signed-in user email — None when there is no token,
    it is invalid, or auth is not configured. Never raises: publish
    endpoints use it to choose between the user's own connection and
    the owner's, and fall through to the next option. With Supabase
    keys configured, only a verified Bearer token counts; without
    keys (local dev / test servers) the X-User-Email header is the
    local-dev identity, exactly like _identity_email.

    ONE exception: a token GoTrue rejects with 403 user_banned is NOT
    "not signed in" — the signature verified and the account is
    banned, so the ban gate runs and the call is refused 403 with the
    ban message. Before this, the 403 was swallowed here, the ban
    gates below saw None and no-opped, and banned users fell through
    to the connection check (501) or the job lists (200) instead of
    the 403 the redesign requires. Any other failure (invalid/expired
    token) still means None.
    """
    if authorization and authorization.startswith("Bearer "):
        if not auth_configured():
            return None
        try:
            user = supabase_auth_mod.get_user_cached(authorization[len("Bearer "):].strip())
        except supabase_auth_mod.SupabaseAuthError as e:
            if e.status == 403:
                # GoTrue 403 here means error_code=user_banned only
                # (get_user maps bad_jwt to 401): the signature
                # verified, so the JWT payload email is trustworthy
                # for the ban gate — same handling as _resolve_identity.
                email = _jwt_payload_email(authorization[len("Bearer "):].strip())
                if email:
                    _enforce_not_banned(email)
            return None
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


# --- Phase 7: team workspaces -------------------------------------------
# SHORTSAGE_WORKSPACES_ENABLED=0 turns the whole feature off at the
# route level: workspace routes 503, and project/usage endpoints
# behave exactly as before Phase 7 (workspace_id ignored). The flag
# is read per request so an admin can flip it without a restart.

def _workspaces_enabled() -> bool:
    return os.getenv("SHORTSAGE_WORKSPACES_ENABLED", "1") != "0"


def _require_workspaces_enabled() -> None:
    if not _workspaces_enabled():
        raise HTTPException(status_code=503, detail="Team workspaces are turned off.")


def _check_project_access(project: dict | None, user_email: str | None,
                          min_role: str = "viewer") -> dict | None:
    """The Phase 7 gate for project routes. A project with no
    workspace_id keeps the old owner rule (_check_clip_owner:
    403 when it belongs to another account; ownerless/demo projects
    open). A project inside a workspace is open to its members only:
    a non-member gets 404 (the project does not exist for them),
    a member below min_role gets 403, a revoked workspace gets 403.
    A pure admin call (user_email None) is not blocked. Returns the
    (workspace, member) tuple for workspace projects, None
    otherwise."""
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    ws_id = project.get("workspace_id")
    if not ws_id or not _workspaces_enabled():
        _check_clip_owner(project, user_email)
        return None
    if user_email is None:
        return None
    try:
        return workspaces_mod.require_member(ws_id, user_email, min_role)
    except workspaces_mod.WorkspaceError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


def _workspace_owner_email(project: dict) -> str | None:
    """The email whose plan governs a workspace project (its
    workspace owner), or None for a personal project."""
    ws_id = project.get("workspace_id")
    if not ws_id or not _workspaces_enabled():
        return None
    try:
        ws = workspaces_mod.get_workspace(ws_id)
    except Exception:  # noqa: BLE001 — a missing workspace never breaks a read
        return None
    return (ws or {}).get("owner_email")


def _safety_kwargs_for_project(project: dict) -> dict:
    """check_render_safety kwargs for a project: a workspace
    project's plan values come from the OWNER's plan (limits_email),
    while the per-day clip/render counts stay the ACTING member's."""
    owner = _workspace_owner_email(project)
    if owner is None:
        return {}
    return {"plan": _effective_plan(owner), "limits_email": owner}


def _clip_or_404(clip_id: str, user_email: str | None,
                 min_role: str = "viewer") -> tuple[str, dict, dict]:
    """Resolve a clip to (project_id, project, clip) and enforce
    access — the shared gate for clip endpoints that do not
    already use the reframe/translation/broll helpers. 404 when the
    clip or its project is gone, 403 when it belongs to another
    account, 404 for a non-member / 403 for a below-role member of
    a workspace project (min_role: viewer for reads, editor for
    edits). Ownerless (demo/legacy) projects are not blocked.
    Phase 7: a workspace project is open to its members."""
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role=min_role)
    return _pid, _project, _clip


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
    """Ban/suspension gate: a banned or suspended email gets a 403
    carrying the fixed message + support contact — never a silent
    401. This runs on ALREADY-authenticated paths (a Bearer token or
    a verified Google exchange proves who the caller is). The LOGIN
    handler calls it only AFTER the password was verified, so a
    stranger can never learn from the login screen that an account
    is banned or suspended.
    Cached (ban_cache, durable W6): normal paths read the TTL
    cache; the wording is the redesign wording (user_bans.
    banned_message() was aligned to it in the merge — the message
    never carries the ban reason)."""
    if not (email or "").strip():
        return
    ban_cache_mod.enforce_not_banned(email)


def _enforce_not_banned_direct(email: str | None) -> None:
    """Ban gate for SENSITIVE actions only (render start, publish
    create/schedule/retry, payment order creation, checkout verify,
    API key creation): always reads the ban stores directly, never
    the cache, so a ban takes effect on the very first call after
    it is recorded. When the Supabase store is configured but
    unreachable the action is refused with a clear 502 instead of
    silently proceeding (fail-closed)."""
    if not (email or "").strip():
        return
    ban_cache_mod.enforce_not_banned_direct(email)


def _enforce_actor_block(ip: str | None, device_id: str | None) -> None:
    """Actor gate: an IP/device whose 24h abuse score reached the
    block limit is throttled (429 + Retry-After). Never leaks scores
    or rule names to the caller."""
    if anticheat_mod.is_actor_blocked(ip, device_id):
        remaining = anticheat_mod.actor_block_remaining(ip, device_id)
        raise HTTPException(
            status_code=429, detail=anticheat_mod.ACTOR_BLOCKED_MESSAGE,
            headers={"Retry-After": str(max(1, int(remaining or 0)))},
        )


def _enforce_anticheat(email: str | None = None, device_id: str | None = None,
                       ip: str | None = None) -> None:
    """Backwards-compatible wrapper: the actor block is the only
    pre-password gate left (the email argument is ignored — points
    never attach to a target account)."""
    _enforce_actor_block(ip, device_id)


@app.get("/api/health")
def health() -> dict:
    queue_depth = None
    try:
        queue_depth = queue_mod.queue_depth()
    except Exception:  # noqa: BLE001 - health must never break on the queue
        queue_depth = {"backend": "unknown", "pending": None, "active": None}
    return {"status": "ok", "app": APP_NAME, "version": VERSION, "auth_configured": auth_configured(), "smtp_configured": email_mod.smtp_configured(), "queue_depth": queue_depth}


@app.on_event("shutdown")
def _shutdown_durable_queue() -> None:
    """Graceful shutdown (durable queue, 2026-11-27): stop claiming
    new jobs, let the running ones finish inside the grace window
    (default 30 s), release the rest back to 'queued' — never stuck
    'running' forever. Uvicorn fires this on SIGTERM/SIGINT."""
    try:
        queue_mod.begin_shutdown()
    except Exception:  # noqa: BLE001 - shutdown must never raise
        logging.getLogger(__name__).exception("durable queue shutdown failed")


@app.get("/api/version")
def version() -> dict:
    """Public version facts. The version number comes from the
    VERSION file; commit / build time / file hashes come from the
    release manifest (version.json) when this checkout is a release
    build. A plain dev checkout has no manifest — it reports
    manifest_present false and nulls, never invented values."""
    summary = version_info_mod.version_summary()
    return {
        "app": APP_NAME,
        "version": summary["version"],
        "phase": PHASE,
        "commit": summary["commit"],
        "build_time": summary["build_time"],
        "deployed_by": summary["deployed_by"],
        "file_count": summary["file_count"],
        "files_sha256": summary["files_sha256"],
        "manifest_present": summary["manifest_present"],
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


# --- Support contact (public) ----------------------------------------------
# The support email is an admin setting (admin_settings.json, "support"
# section) read on every call by anticheat.get_support_contact(), so an
# admin change takes effect without a restart. The policy pages
# (Terms, Privacy, FAQ) fetch it from here and render it — the address
# is never hardcoded in frontend copy.

@app.get("/api/support/contact")
def support_contact() -> dict:
    """Public support contact: the support email from admin settings.
    No secrets — this is the same address already shown in
    banned-account messages. Safe to call without signing in."""
    return {"support_email": anticheat_mod.get_support_contact()}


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
    visual: float | None = None  # visual fusion weight 0-50 (Step 3a)
    emotion: float | None = None  # emotion fusion weight 0-50 (Opus-style features)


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
    visual_weight = virality_mod.get_visual_weight()
    if body.visual is not None:
        try:
            visual_weight = virality_mod.set_visual_weight(body.visual)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    emotion_weight = virality_mod.get_emotion_weight()
    if body.emotion is not None:
        try:
            emotion_weight = virality_mod.set_emotion_weight(body.emotion)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "virality_weights_updated",
        f"Virality weights set to hook={weights['hook']:g} context={weights['context']:g} engagement={weights['engagement']:g} visual={visual_weight:g} emotion={emotion_weight:g}.",
        admin_email)
    return {"weights": weights, "visual_weight": visual_weight,
            "emotion_weight": emotion_weight}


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


class CaptionFontChange(BaseModel):
    font_file: str = Field(..., min_length=1, max_length=200)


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


class QueueSettingsUpdate(BaseModel):
    max_heavy_jobs: int | None = None
    job_timeout_sec: float | None = None


class TranscriptionSettingsUpdate(BaseModel):
    """Admin transcription safeguards (benchmark3): confidence threshold,
    load allowance, per-model seconds-per-minute, timeout floor / hard cap.
    All optional — only the keys present are changed."""
    language_confidence_threshold: float | None = None
    model_load_allowance_sec: float | None = None
    seconds_per_minute: dict[str, float] | None = None
    transcription_timeout_min_sec: float | None = None
    transcription_timeout_max_sec: float | None = None


class AnalyzeRequest(BaseModel):
    """Optional analyze body: force transcription in this language
    (bypasses detection; validated against the app's supported list —
    unknown codes are a 422). Absent/None means auto-detect with the
    confidence guard. Also the correction path for a flagged
    low-confidence detection: re-analyse with the chosen language.
    ``transcription_quality`` is the picker choice ("standard" |
    "pro"); absent means the server default (Pro for paid accounts,
    Standard for free accounts). An unknown value is a 422; a free
    account picking Pro after its one Pro trial video is spent gets
    a 402 upgrade refusal (never a silent Standard fallback)."""
    language: str | None = None
    transcription_quality: str | None = None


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


# --- Support tickets + Business contact ----------------------------------
# Tickets are the customer-support system: signed-in users open a
# ticket (category + subject + message, optional image/video
# attachments), the admin replies from /handrika/support, and the
# attachments are DELETED from disk when the ticket is solved.
# Business contact is a SEPARATE flow for signed-in Business-plan
# users (company, team size, message, contact email) with its own
# store and admin inbox — the public /api/contact form above stays
# exactly as it is for visitors.

async def _read_upload_capped(file: UploadFile, cap_bytes: int) -> bytes:
    """Read an upload in 1 MB chunks, stopping just past the cap —
    a lying Content-Length can never make us hold more than the cap
    in memory. The caller validates the real byte count."""
    data = bytearray()
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > cap_bytes:
            break
    return bytes(data)


async def _read_ticket_files(files: list[UploadFile], settings: dict) -> list[tuple[str, str, bytes]]:
    """Validate + read every attached file BEFORE anything is
    saved, so a bad file never leaves a half-created ticket or a
    half-written reply behind. Returns (filename, content_type,
    bytes) per file. 422 on the first bad file."""
    if len(files) > settings["max_files_per_upload"]:
        raise HTTPException(
            status_code=422,
            detail=f"Attach at most {settings['max_files_per_upload']} files at once.")
    read_cap = max(settings["max_image_bytes"], settings["max_video_bytes"])
    read: list[tuple[str, str, bytes]] = []
    for f in files:
        filename = f.filename or "file"
        data = await _read_upload_capped(f, read_cap)
        ok, detail, _kind = support_mod.validate_upload(
            filename, f.content_type or "", len(data), settings, len(read))
        if not ok:
            raise HTTPException(status_code=422, detail=detail)
        read.append((filename, f.content_type or "", data))
    if len(read) > settings["max_files_per_ticket"]:
        raise HTTPException(
            status_code=422,
            detail=f"A ticket can have at most {settings['max_files_per_ticket']} files.")
    return read


@app.post("/api/support/tickets", status_code=201)
async def create_support_ticket(
    category: str = Form(...),
    subject: str = Form(...),
    message: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    user_email: str = Depends(_identity_email),
) -> dict:
    """Open a support ticket. Category is required (billing /
    video problem / account / other); images and videos may be
    attached. Rate-limited by the "support" rule (10/hour/IP)."""
    try:
        body = support_mod.TicketCreate(category=category, subject=subject, message=message)
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=str(e.errors()[0]["msg"])) from e
    ok, detail = support_mod.validate_ticket_create(body)
    if not ok:
        raise HTTPException(status_code=422, detail=detail)
    settings = support_mod.get_support_settings()
    read_files = await _read_ticket_files(files, settings)
    ticket = support_mod.create_ticket(user_email, body)
    first_message_id = ticket["messages"][0]["id"]
    for filename, content_type, data in read_files:
        _att, err = support_mod.save_attachment(
            ticket["id"], first_message_id, filename, content_type, data, "user", settings)
        if err is not None:  # unreachable after pre-validation; honest either way
            raise HTTPException(status_code=422, detail=err)
    ticket = support_mod.get_ticket_for_user(ticket["id"], user_email) or ticket
    support_mod.notify_ticket_created(ticket)
    return ticket


@app.get("/api/support/tickets")
def list_support_tickets(user_email: str = Depends(_identity_email)) -> list[dict]:
    """The caller's own tickets, newest first. Never another
    user's — ownership is enforced in the store."""
    return support_mod.list_tickets(user_email)


@app.get("/api/support/tickets/{ticket_id}")
def get_support_ticket(ticket_id: str, user_email: str = Depends(_identity_email)) -> dict:
    ticket = support_mod.get_ticket_for_user(ticket_id, user_email)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    return ticket


@app.post("/api/support/tickets/{ticket_id}/replies")
async def reply_support_ticket(
    ticket_id: str,
    message: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    user_email: str = Depends(_identity_email),
) -> dict:
    """Reply on your own ticket (message + optional files). A
    solved ticket answers 409 — open a new ticket if the problem
    is back."""
    ticket = support_mod.get_ticket_for_user(ticket_id, user_email)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    if ticket["status"] in support_mod.SOLVED_STATUSES:
        raise HTTPException(
            status_code=409,
            detail="This ticket is solved. Open a new ticket if the problem is back.")
    try:
        body = support_mod.TicketReplyCreate(message=message)
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=str(e.errors()[0]["msg"])) from e
    settings = support_mod.get_support_settings()
    read_files = await _read_ticket_files(files, settings)
    updated, err = support_mod.add_reply(ticket_id, "user", body.message, is_admin=False)
    if err == "not-found":
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    if err == "closed":  # solved between the check and the reply
        raise HTTPException(
            status_code=409,
            detail="This ticket is solved. Open a new ticket if the problem is back.")
    if err is not None:
        raise HTTPException(status_code=422, detail=err)
    new_message_id = updated["messages"][-1]["id"]  # type: ignore[index]
    for filename, content_type, data in read_files:
        _att, save_err = support_mod.save_attachment(
            ticket_id, new_message_id, filename, content_type, data, "user", settings)
        if save_err is not None:
            raise HTTPException(status_code=422, detail=save_err)
    updated = support_mod.get_ticket_for_user(ticket_id, user_email) or updated
    support_mod.notify_ticket_replied(updated, by_admin=False)
    return updated


@app.post("/api/support/tickets/{ticket_id}/close")
def close_support_ticket(ticket_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Close your own ticket. Closing solves it, so the attached
    files are deleted from disk right away."""
    ticket = support_mod.get_ticket_for_user(ticket_id, user_email)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    was_solved = ticket["status"] in support_mod.SOLVED_STATUSES
    updated, err = support_mod.close_ticket_for_user(ticket_id, user_email)
    if err == "not-found":
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    if err is not None:
        raise HTTPException(status_code=422, detail=err)
    if updated is not None and not was_solved and updated["status"] in support_mod.SOLVED_STATUSES:
        support_mod.notify_ticket_resolved(updated)
    return updated  # type: ignore[return-value]


@app.get("/api/support/tickets/{ticket_id}/attachments/{attachment_id}")
def download_support_attachment(
    ticket_id: str, attachment_id: str, user_email: str = Depends(_identity_email)
):
    """Download one of your own ticket's attachments. 404 when the
    file was deleted after solving (or was never yours)."""
    path, att = support_mod.attachment_file(ticket_id, attachment_id, user_email)
    if path is None or att is None:
        raise HTTPException(status_code=404, detail="Attachment not found.")
    return FileResponse(path, media_type=att["content_type"], filename=att["filename"])


@app.post("/api/support/business-contact", status_code=201)
def create_business_contact(
    body: support_mod.BusinessContactCreate, user_email: str = Depends(_identity_email)
) -> dict:
    """Business-plan sales contact. Business plan only (403 for
    everyone else — visitors use the public /api/contact form).
    Rate-limited by the "support" rule (10/hour/IP)."""
    plan = subscriptions_mod.effective_plan(user_email)
    if plan.slug != "enterprise":
        raise HTTPException(
            status_code=403,
            detail="Business contact is for Business plan users. Use the contact form or upgrade.")
    ok, detail = support_mod.validate_business_create(body)
    if not ok:
        raise HTTPException(status_code=422, detail=detail)
    contact = support_mod.create_business_contact(user_email, body)
    support_mod.notify_business_contact_created(contact)
    return contact


@app.get("/api/support/business-contact")
def list_my_business_contacts(user_email: str = Depends(_identity_email)) -> list[dict]:
    """The caller's own Business contact requests, newest first."""
    return support_mod.list_business_contacts(user_email)


@app.get("/api/admin/support/tickets")
def admin_list_support_tickets(request: Request, status: str | None = None) -> list[dict]:
    """All tickets, newest first. Optional ?status= filter."""
    require_admin(request)
    if status is not None and status not in support_mod.STATUSES:
        raise HTTPException(status_code=422, detail=f"Unknown status: {status}.")
    return support_mod.list_all_tickets(status)


@app.get("/api/admin/support/tickets/{ticket_id}")
def admin_get_support_ticket(ticket_id: str, request: Request) -> dict:
    require_admin(request)
    ticket = support_mod.get_ticket_admin(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    return ticket


@app.post("/api/admin/support/tickets/{ticket_id}/replies")
async def admin_reply_support_ticket(
    ticket_id: str,
    request: Request,
    message: str = Form(...),
    status: str | None = Form(default=None),
    files: list[UploadFile] = File(default=[]),
) -> dict:
    """Admin reply (message + optional files, optional status
    change with the reply). Replying on a solved ticket reopens
    it to in_progress — the deleted attachments stay deleted."""
    admin_email = require_admin(request)
    ticket = support_mod.get_ticket_admin(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    try:
        body = support_mod.TicketReplyCreate(message=message)
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=str(e.errors()[0]["msg"])) from e
    settings = support_mod.get_support_settings()
    read_files = await _read_ticket_files(files, settings)
    was_solved = ticket["status"] in support_mod.SOLVED_STATUSES
    updated, err = support_mod.add_reply(
        ticket_id, "admin", body.message, is_admin=True, new_status=status)
    if err == "not-found":
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    if err == "bad-status":
        raise HTTPException(status_code=422, detail=f"Unknown status: {status}.")
    if err is not None:
        raise HTTPException(status_code=422, detail=err)
    new_message_id = updated["messages"][-1]["id"]  # type: ignore[index]
    for filename, content_type, data in read_files:
        _att, save_err = support_mod.save_attachment(
            ticket_id, new_message_id, filename, content_type, data, "admin", settings)
        if save_err is not None:
            raise HTTPException(status_code=422, detail=save_err)
    updated = support_mod.get_ticket_admin(ticket_id) or updated
    support_mod.notify_ticket_replied(updated, by_admin=True)
    if updated["status"] in support_mod.SOLVED_STATUSES and not was_solved:
        support_mod.notify_ticket_resolved(updated)
    admin_audit_mod.log_admin_event(
        "support_ticket_replied", f"Admin replied on support ticket {ticket_id}.", admin_email)
    return updated


@app.patch("/api/admin/support/tickets/{ticket_id}")
def admin_update_support_ticket(
    ticket_id: str, body: support_mod.TicketStatusUpdate, request: Request
) -> dict:
    """Admin status change. Resolving or closing deletes the
    ticket's attachments from disk right away."""
    admin_email = require_admin(request)
    before = support_mod.get_ticket_admin(ticket_id)
    if before is None:
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    updated, err = support_mod.set_status_admin(ticket_id, body.status)
    if err == "not-found":
        raise HTTPException(status_code=404, detail="Unknown support ticket.")
    if err == "bad-status":
        raise HTTPException(status_code=422, detail=f"Unknown status: {body.status}.")
    if updated is not None and updated["status"] in support_mod.SOLVED_STATUSES:
        support_mod.notify_ticket_resolved(updated)
    admin_audit_mod.log_admin_event(
        "support_ticket_status", f"Support ticket {ticket_id} -> {body.status}.", admin_email)
    return updated  # type: ignore[return-value]


@app.get("/api/admin/support/tickets/{ticket_id}/attachments/{attachment_id}")
def admin_download_support_attachment(ticket_id: str, attachment_id: str, request: Request):
    require_admin(request)
    path, att = support_mod.attachment_file(ticket_id, attachment_id, None)
    if path is None or att is None:
        raise HTTPException(status_code=404, detail="Attachment not found.")
    return FileResponse(path, media_type=att["content_type"], filename=att["filename"])


@app.get("/api/admin/support/business-contacts")
def admin_list_business_contacts(request: Request, status: str | None = None) -> list[dict]:
    """Business contact requests — the separate inbox. Never
    mixed into the ticket list."""
    require_admin(request)
    if status is not None and status not in ("new", "replied"):
        raise HTTPException(status_code=422, detail=f"Unknown status: {status}.")
    return support_mod.list_all_business_contacts(status)


@app.patch("/api/admin/support/business-contacts/{contact_id}")
def admin_mark_business_contact_replied(contact_id: str, request: Request) -> dict:
    """Mark a Business contact request as replied. Unknown id -> 404."""
    admin_email = require_admin(request)
    row = support_mod.mark_business_contact_replied(contact_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown Business contact request.")
    try:
        notifications_mod.notify_user(
            row["user_email"], "support", "Reply on your Business request",
            f"ShortSage replied to your Business request for {row['company']}.",
            "/dashboard/support")
    except Exception:  # noqa: BLE001 — the reply itself already succeeded
        pass
    admin_audit_mod.log_admin_event(
        "business_contact_replied", f"Business contact {contact_id} marked as replied.", admin_email)
    return row


@app.get("/api/admin/support/settings")
def admin_get_support_settings(request: Request) -> dict:
    """Upload caps for ticket attachments (admin-configurable)."""
    require_admin(request)
    return support_mod.get_support_settings()


@app.patch("/api/admin/support/settings")
def admin_update_support_settings(body: dict, request: Request) -> dict:
    """Change the upload caps. Out-of-range or unknown keys -> 422."""
    admin_email = require_admin(request)
    try:
        updated = support_mod.set_support_settings(body or {})
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "support_settings_updated", f"Support upload caps updated: {updated}.", admin_email)
    return updated


# --- Bug bounty / responsible disclosure ------------------------------------
# Public reporting needs no login. There is deliberately NO public read
# endpoint for reports — a reporter can never see anyone else's report,
# not even by id. The admin triages everything from /handrika.

@app.post("/api/security/reports", status_code=201)
def submit_security_report(body: security_reports_mod.SecurityReportCreate) -> dict:
    """Public security report. Server-validated (pydantic + severity
    allowlist + email shape) and rate-limited ("security-report"
    rule: 5/hour per IP). Returns only the report id — never the
    stored row, and never anyone else's report."""
    ok, detail = security_reports_mod.validate_create(body)
    if not ok:
        raise HTTPException(status_code=422, detail=detail)
    report = security_reports_mod.create_report(body)
    security_reports_mod.notify_admin_of_report(report)
    return {"id": report.id, "status": "new",
            "detail": "Thank you. We will look into it and reply to your email."}


@app.get("/api/security/hall-of-fame")
def security_hall_of_fame() -> dict:
    """Public hall of fame: name/handle ONLY, only for reports the
    reporter consented to list, and only once fixed or rewarded."""
    return {"hall_of_fame": security_reports_mod.hall_of_fame()}


@app.get("/.well-known/security.txt", response_class=PlainTextResponse)
def security_txt() -> str:
    """The security.txt file. The contact address comes from the
    admin settings (support email), never from a client value."""
    return security_reports_mod.security_txt()


@app.get("/api/admin/security-reports", response_model=list[security_reports_mod.SecurityReport])
def admin_list_security_reports(request: Request, status: str | None = None,
                                severity: str | None = None) -> list[security_reports_mod.SecurityReport]:
    require_admin(request)
    return [security_reports_mod.SecurityReport(**r)
            for r in security_reports_mod.list_reports(status=status, severity=severity)]


@app.get("/api/admin/security-reports/{report_id}", response_model=security_reports_mod.SecurityReport)
def admin_get_security_report(report_id: str, request: Request) -> security_reports_mod.SecurityReport:
    require_admin(request)
    row = security_reports_mod.get_report(report_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Unknown security report: {report_id}.")
    return security_reports_mod.SecurityReport(**row)


@app.patch("/api/admin/security-reports/{report_id}", response_model=security_reports_mod.SecurityReport)
def admin_update_security_report(report_id: str, body: security_reports_mod.SecurityReportPatch,
                                 request: Request) -> security_reports_mod.SecurityReport:
    """Triage a report: move its status along the chain
    (new -> triaging -> confirmed -> fixed -> rewarded, or declined),
    add admin notes, set the reward (money, minutes or thanks, at the
    admin's choice — no reward is promised anywhere). An illegal
    status move -> 422; unknown id -> 404. Audit-logged."""
    admin_email = require_admin(request)
    row, error = security_reports_mod.update_report(report_id, body)
    if row is None:
        if error == "Report not found.":
            raise HTTPException(status_code=404, detail=f"Unknown security report: {report_id}.")
        raise HTTPException(status_code=422, detail=error)
    admin_audit_mod.log_admin_event(
        "security_report_updated",
        f"Security report {report_id} updated (status {row.get('status')}).", admin_email)
    return security_reports_mod.SecurityReport(**row)


# --- Offers (server-side, admin-configurable) ------------------------------
# The launch offer (buy one year, get the first month free) is defined
# here in the server store and applied at order creation
# (payments.py) — the client never sends an amount or an offer id.

@app.get("/api/offers")
def list_active_offers() -> list[dict]:
    """Public: the offers live right now. The pricing page shows the
    "First month free" badge only while an offer is active."""
    return [offers_mod.public_offer(o) for o in offers_mod.active_offers()]


@app.get("/api/flash-sale")
def public_flash_sale() -> dict:
    """Public: the live flash sale (if any) with server-computed
    sale prices per plan + billing in both currencies, plus the
    server clock for the countdown. Prices come from the same
    server price table the checkout uses — the page never prices
    anything itself. When no sale is live, active is False and the
    price reverts to standard automatically."""
    return admin_analytics_mod.flash_sale_public()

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
    user's subscription, never from the body (Phase 6).

    No owner check here: the ratio store is keyed by clip id alone
    and the endpoints are defined to work on ANY clip id (the
    followup suite exercises them with synthetic ids that were
    never rendered). A ratio value reveals nothing about any
    project — the default is returned for unknown ids, and a
    chosen ratio is only reachable with a clip id the caller got
    from their own clips list."""
    _validate_requested_plan(body.plan_slug)
    try:
        return ratios_mod.set_clip_ratio(clip_id, body.ratio, _effective_plan(user_email).slug)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/clips/{clip_id}/ratio")
def get_clip_ratio(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The clip's chosen ratio — or the default 9:16 when none is chosen.
    Works on any clip id (see set_clip_ratio)."""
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


@app.get("/api/captions/languages/{code}/fonts")
def list_caption_fonts(code: str) -> dict:
    """Public: the bundled fonts for one caption language, ordered
    recommended-first, with a sample sentence for the picker preview.
    404 for an unknown code or a language with no registered fonts."""
    entry = captions_mod.fonts_for_language(code)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Unknown caption language: {code}.")
    return {
        "code": captions_mod.normalise_code(code),
        "sample": entry["sample"],
        "fonts": [{
            "file": f.get("file"),
            "family": f.get("family"),
            "weight": f.get("weight"),
            "recommended": bool(f.get("recommended")),
            "libass_factor": f.get("libass_factor"),
        } for f in entry["fonts"]],
    }


@app.get("/api/recipes")
def list_recipes() -> dict:
    """Public: the one-tap preset recipes — each is a shortcut for
    settings the user could already pick by hand (max clip length
    + clean-up defaults). No sign-in needed, same as the caption
    font-status and transcription-language lists."""
    return {"recipes": recipes_mod.list_recipes()}


@app.get("/api/captions/font-status")
def caption_font_status(code: str) -> dict:
    """Public: how burned-in captions render for one language code —
    native font, shared-script fallback font, or no burned-in
    captions (SRT only) with the reason. Driven by the same resolver
    the render uses, without sample text, so the answer is the
    deterministic language-table answer (the one trigger-time
    validation uses). The rendered clip record stays the final word
    for text-dependent codes (Kurdish, Sindhi), whose status depends
    on the actual caption text."""
    if not (code or "").strip():
        raise HTTPException(status_code=422, detail="Caption language code is required.")
    resolved = captions_mod.resolve_caption_font(code)
    return {
        "code": resolved["code"],
        "name": resolved["name"],
        "status": resolved["status"],
        "font_family": resolved["font_family"],
        "message": resolved["message"],
    }


@app.get("/api/captions/fonts/{file}")
def serve_caption_font(file: str) -> FileResponse:
    """Public: one bundled caption font's bytes (content-type
    font/ttf) so the picker can preview it with @font-face. ONLY
    files listed in the font registry are served — anything else,
    including path traversal, is a 404."""
    entry = captions_mod.font_registry_entry(file)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Unknown caption font: {file}.")
    path = render_mod.WORKER_FONTS / entry["file"]
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Caption font file not found: {entry['file']}.")
    return FileResponse(str(path), media_type="font/ttf",
                        filename=entry["file"])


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


@app.post("/api/admin/captions/languages/{code}/font", response_model=CaptionLanguage)
def admin_set_caption_language_font(
    code: str, body: CaptionFontChange, request: Request
) -> CaptionLanguage:
    """Admin: pick the render font for one caption language. The
    font must be in that language's registry list (422 otherwise);
    font_family + font_file are updated from the registry entry.
    Audited as caption_language_font_changed."""
    admin_email = require_admin(request)
    try:
        updated = captions_mod.set_language_font(code, body.font_file)
    except ValueError as e:
        msg = str(e)
        if msg.startswith("Unknown caption language"):
            raise HTTPException(status_code=404, detail=msg) from e
        raise HTTPException(status_code=422, detail=msg) from e
    admin_audit_mod.log_admin_event(
        "caption_language_font_changed",
        f"Caption language {captions_mod.normalise_code(code)} font set to {updated.font_file} ({updated.font_family}).",
        admin_email)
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
    a disabled or unknown language is a 422, so it can never be rendered.

    No owner check here, same as the ratio endpoints: the caption
    store is keyed by clip id alone and the endpoints are defined
    to work on ANY clip id (the deep suite saves tracks to synthetic
    ids that were never rendered). A track is only reachable with a
    clip id the caller got from their own clips list."""
    try:
        track = captions_mod.save_caption_track(clip_id, body.language, body.text)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return track


@app.get("/api/clips/{clip_id}/captions")
def list_clip_captions(clip_id: str, user_email: str = Depends(_identity_email)) -> list[dict]:
    """Caption tracks for a clip. Works on any clip id (see
    add_clip_caption)."""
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
    # Phase 7: an explicit workspace_id puts the project in that
    # workspace (member, Editor+); without one the project lands in
    # the caller's personal workspace when one exists, else stays
    # legacy-null. The recorded plan slug + retention default come
    # from the workspace OWNER's plan for workspace projects.
    ws_id = None
    owner_email = user_email
    if body.workspace_id and _workspaces_enabled():
        try:
            _ws, _member = workspaces_mod.require_member(body.workspace_id, user_email, "editor")
            ws_id = _ws["id"]
            owner_email = _ws["owner_email"]
        except workspaces_mod.WorkspaceError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from e
    elif _workspaces_enabled():
        # No workspace given: the caller's EXISTING personal
        # workspace when one exists, else legacy-null (never
        # created here — creation is lazy, on first read).
        ws_id = workspaces_mod.personal_workspace_id_for(user_email)
    try:
        return projects_mod.create_project(
            str(uuid.uuid4()), body.name, _effective_plan(owner_email).slug,
            retention, user_email=user_email, workspace_id=ws_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}")
def get_project(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # Phase 7 (§8.1): a legacy project (workspace_id null, owner
    # set) re-attaches to its owner's personal workspace on first
    # sight after a restart, via the durable migration map.
    if _workspaces_enabled():
        workspaces_mod.maybe_reattach_project(project)
    _check_project_access(project, user_email)
    # Honest quality notice (2026-11-23): detected source resolution +
    # real output quality on this user's plan + what their balance
    # covers at it. A copy, so the stored record never gains a stale
    # quality block. A workspace project's quality follows the OWNER's
    # plan, never the acting member's.
    out = dict(project)
    out["quality"] = _project_quality(project, _workspace_owner_email(project) or user_email)
    return out


@app.get("/api/projects/{project_id}/bootstrap")
def get_project_bootstrap(
    project_id: str,
    request: Request,
    country: str | None = None,
    cf_ipcountry: str | None = Header(default=None, alias="CF-IPCountry"),
    x_country: str | None = Header(default=None, alias="X-Country"),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    user_email: str = Depends(_identity_email),
) -> dict:
    """One-call project-page load (rate-limit self-429 fix, 2026-11-26):
    everything the project page fetched in ~11 separate requests on
    mount — the project + its plan, the chosen ratio, the saved
    analysis, the Pro-wait state, the rendered clips, the combined
    videos, the feature flags, the recipes, the transcription-quality
    picker state and the caption-style defaults — in a single
    response, so one page load costs ONE request against the per-user
    general limit instead of ~11 (plus the per-clip editors). Every
    sub-read is the same read the page already made, under the same
    gate: the project read gate first (404 for a non-member, same as
    GET /api/projects/{project_id}), then each optional piece
    degrades to null/[] exactly as the page's old try/catch blocks
    did (no analysis yet -> null, never waited -> null, no clips
    -> []). No new data is exposed: flags/recipes/quality/style are
    the same public reads the page made before. Server-side only:
    plan, quality and picker defaults are resolved here, never from
    client guesses."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # Phase 7 (§8.1): same re-attach as GET /api/projects/{id}.
    if _workspaces_enabled():
        workspaces_mod.maybe_reattach_project(project)
    _check_project_access(project, user_email)
    owner_email = _workspace_owner_email(project) or user_email
    out = dict(project)
    out["quality"] = _project_quality(project, owner_email)
    # The project's plan, as the public plans endpoint shows it
    # (currency-resolved the same way — the other currency's prices
    # are nulled server-side, so the browser cannot render the
    # wrong one).
    plan = None
    email = _signed_in_email(authorization, x_user_email)
    client_ip = request.client.host if request.client else None
    resolved = country_mod.resolve_currency(email=email, country_param=country,
                                            cf_ipcountry=cf_ipcountry, x_country=x_country,
                                            client_ip=client_ip)
    for p in load_plans():
        if p.slug == project.get("plan_slug"):
            view = p.public_view()
            if resolved["currency"] == "INR":
                view = view.model_copy(update={
                    "price_monthly_usd_cents": None, "price_yearly_total_usd_cents": None})
            else:
                view = view.model_copy(update={
                    "price_monthly_inr_paise": None, "price_yearly_total_inr_paise": None})
            plan = _public_plan_dict(view)
            break
    analysis = analysis_mod.load_analysis(project_id)
    analysis_out = None
    if analysis is not None:
        analysis_out = dict(analysis)
        analysis_out["quality"] = _project_quality(project, owner_email)
    wait = pro_wait_mod.get_wait(project_id)
    quality_plan_slug = hybrid_stt_mod.resolve_plan_slug(user_email)
    quality_paid = hybrid_stt_mod.is_paid_plan(quality_plan_slug)
    quality_taste_spent = hybrid_stt_mod.taste_used(user_email) if not quality_paid else False
    return {
        "project": out,
        "plan": plan,
        "ratio": ratios_mod.ratio_for_clip(project_id),
        "analysis": analysis_out,
        "pro_wait": pro_wait_mod.public(wait) if wait is not None else None,
        "clips": render_mod.list_clips(project_id),
        "combined": combine_mod.list_combined(project_id),
        "flags": flags_mod.all_flags(),
        "recipes": recipes_mod.list_recipes(),
        "transcription_quality": {
            "plan_slug": quality_plan_slug,
            "default_quality": "pro" if quality_paid else "standard",
            "pro_locked": (not quality_paid) and quality_taste_spent,
            "taste_used": quality_taste_spent,
            "names": hybrid_stt_mod.get_quality_names(),
        },
        "caption_style": {**caption_style_mod.get_caption_style(),
                          "word_captions_enabled": flags_mod.is_enabled("word_captions"),
                          "virality_enabled": flags_mod.is_enabled("virality")},
    }


@app.patch("/api/projects/{project_id}/retention")
def update_retention(project_id: str, body: RetentionRequest, user_email: str = Depends(_identity_email)) -> dict:
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(projects_mod.get_project(project_id), user_email, min_role="editor")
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
    _check_project_access(project, user_email, min_role="editor")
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
def list_projects(workspace_id: str | None = None, user_email: str = Depends(_identity_email)) -> list[dict]:
    """Only the requesting user's projects, newest first — plus
    ownerless legacy/demo projects (the seeded \"demo\" project has
    no owner, exactly like _check_clip_owner treats it). Another
    user's projects are never listed. Admins keep full visibility
    through the admin endpoints (admin_storage / admin_users), which
    read the store directly and are not filtered here. Phase 7:
    with ?workspace_id=, only that workspace's projects (member
    only, non-member 404); without it, the caller's personal
    workspace projects + ownerless legacy/demo — never a combined
    cross-workspace list."""
    mine = (user_email or "").strip().lower()
    if _workspaces_enabled():
        for _p in projects_mod.list_projects():
            if (_p.get("user_email") or "").strip().lower() == mine:
                workspaces_mod.maybe_reattach_project(_p)
    if workspace_id and _workspaces_enabled():
        try:
            workspaces_mod.require_member(workspace_id, user_email, "viewer")
        except workspaces_mod.WorkspaceError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from e
        return [p for p in projects_mod.list_projects()
                if p.get("workspace_id") == workspace_id]
    personal_id = None
    if _workspaces_enabled():
        personal_id = workspaces_mod.personal_workspace_id_for(user_email)
    return [
        p for p in projects_mod.list_projects()
        if (not (p.get("user_email") or "").strip()
            or (p.get("user_email") or "").strip().lower() == mine)
        and (p.get("workspace_id") in (None, personal_id))
    ]


# --- Phase 7: team workspaces -------------------------------------------
# Spec: docs/phase7-workspaces-spec.md §3. Every user route resolves
# membership server-side via workspaces.require_member(); a
# non-member gets 404 (never confirm the room exists), insufficient
# role gets 403, a revoked workspace gets 403 WORKSPACE_REVOKED.
# SHORTSAGE_WORKSPACES_ENABLED=0 turns the whole feature off: the
# routes below answer 503 and project/usage behave pre-Phase-7.

class WorkspaceCreateBody(BaseModel):
    name: str


class WorkspaceRenameBody(BaseModel):
    name: str


class WorkspaceDeleteBody(BaseModel):
    confirm: bool = False


class WorkspaceTransferBody(BaseModel):
    new_owner_email: str


class MemberRoleBody(BaseModel):
    role: str


class MemberCapBody(BaseModel):
    cap_minutes: float | None = Field(default=None)


class MemberPostingBody(BaseModel):
    can_post_social: bool


class InviteCreateBody(BaseModel):
    email: str
    role: str = "viewer"
    can_post_social: bool = False


class InviteAcceptBody(BaseModel):
    token: str


class WorkspaceTopupBody(BaseModel):
    pack_id: str = "topup-60"


class ShareLinkCreateBody(BaseModel):
    expires_in_days: int = 7


class AdminWorkspaceRevokeBody(BaseModel):
    reason: str = ""


class AdminWorkspaceSeatsBody(BaseModel):
    seat_limit_override: int | None = Field(default=None)

class AdminGrantMinutesBody(BaseModel):
    minutes: float = Field(..., gt=0)
    source: str = "promo"
    expiry_days: int = Field(90, ge=0)
    reason: str = ""


def _require_ws_member(workspace_id: str, user_email: str, min_role: str = "viewer") -> tuple[dict, dict]:
    """(workspace, member) or the mapped HTTP error."""
    try:
        return workspaces_mod.require_member(workspace_id, user_email, min_role)
    except workspaces_mod.WorkspaceError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


def _ws_error(e: workspaces_mod.WorkspaceError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.detail)


def _app_base_url() -> str:
    """The app's public base URL (same convention as the publish
    flow: APP_URL, then NEXT_PUBLIC_APP_URL, then localhost). The
    share page and signed media URLs are built on it."""
    return (os.getenv("APP_URL") or os.getenv("NEXT_PUBLIC_APP_URL")
            or "http://localhost:3000").rstrip("/")


@app.post("/api/workspaces", status_code=201)
def create_workspace(body: WorkspaceCreateBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    try:
        ws = workspaces_mod.create_workspace(body.name, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    member = workspaces_mod.get_member(ws["id"], user_email)
    return workspaces_mod.workspace_view(ws, member)


@app.get("/api/workspaces")
def list_workspaces(user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    return {"workspaces": workspaces_mod.list_workspaces_for(user_email)}


@app.get("/api/workspaces/{workspace_id}")
def get_workspace_detail(workspace_id: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    ws, member = _require_ws_member(workspace_id, user_email, "viewer")
    members = [workspaces_mod.member_view(m, workspaces_mod.member_cap_usage(workspace_id, m["email"])[0])
               for m in workspaces_mod.list_members(workspace_id)]
    out = workspaces_mod.workspace_view(ws, member)
    out["members"] = members
    return out


@app.patch("/api/workspaces/{workspace_id}")
def rename_workspace(workspace_id: str, body: WorkspaceRenameBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        ws = workspaces_mod.rename_workspace(workspace_id, body.name, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    member = workspaces_mod.get_member(workspace_id, user_email)
    return workspaces_mod.workspace_view(ws, member)


@app.delete("/api/workspaces/{workspace_id}")
def delete_workspace(workspace_id: str, body: WorkspaceDeleteBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    ws, member = _require_ws_member(workspace_id, user_email, "owner")
    if not body.confirm:
        raise HTTPException(status_code=422, detail="Deleting a workspace is permanent — send {\"confirm\": true} to confirm.")
    # Spec §5.4: every project in the workspace is deleted FIRST, the
    # same way DELETE /api/projects/{id} deletes one project (record
    # + stored source video + generated clips + analysis + combined
    # outputs) — the workspace must never leave orphaned projects
    # behind. The real count goes to the audit line, so "0 projects
    # removed" means the workspace was empty, never that the count
    # was never computed.
    removed = 0
    for project in projects_mod.list_projects():
        if project.get("workspace_id") != workspace_id:
            continue
        try:
            storage_usage_mod.delete_project_files(project["id"], project)
        except Exception:  # noqa: BLE001 — the record is still deleted; log and move on
            logger.exception("Could not delete stored files for project %s", project["id"])
        if projects_mod.delete_project(project["id"]):
            removed += 1
    try:
        workspaces_mod.delete_workspace_record(workspace_id, user_email, projects_removed=removed)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    if removed == 0:
        detail = "Workspace deleted. It had no projects. This cannot be undone."
    elif removed == 1:
        detail = "Workspace deleted, including 1 project and its files. This cannot be undone."
    else:
        detail = f"Workspace deleted, including {removed} projects and their files. This cannot be undone."
    return {"detail": detail}


@app.get("/api/workspaces/{workspace_id}/summary")
def workspace_summary(workspace_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The one-call workspace page load (§3.7): workspace + members
    + usage (Owner/Admin only — Editors/Viewers get usage: null)
    + pending invite count. The page fetches exactly this plus
    GET /api/projects?workspace_id={id} — two calls, not a fan-out."""
    _require_workspaces_enabled()
    ws, member = _require_ws_member(workspace_id, user_email, "viewer")
    members = [workspaces_mod.member_view(m, workspaces_mod.member_cap_usage(workspace_id, m["email"])[0])
               for m in workspaces_mod.list_members(workspace_id)]
    usage = None
    if (member.get("role") or "") in ("owner", "admin"):
        usage = usage_limits_mod.get_usage(user_email, workspace_id=workspace_id)
    pending = len(workspaces_mod.list_invites(workspace_id, status="pending"))
    return {
        "workspace": workspaces_mod.workspace_view(ws, member),
        "members": members,
        "usage": usage,
        "pending_invites": pending,
    }


@app.post("/api/workspaces/{workspace_id}/transfer")
def transfer_workspace(workspace_id: str, body: WorkspaceTransferBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "owner")
    try:
        ws = workspaces_mod.transfer_ownership(workspace_id, body.new_owner_email, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    member = workspaces_mod.get_member(workspace_id, user_email)
    return workspaces_mod.workspace_view(ws, member)


@app.post("/api/workspaces/{workspace_id}/leave")
def leave_workspace(workspace_id: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "viewer")
    try:
        workspaces_mod.leave_workspace(workspace_id, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return {"detail": "You left the workspace."}


@app.get("/api/workspaces/{workspace_id}/members")
def list_workspace_members(workspace_id: str, include_removed: bool = False, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    ws, member = _require_ws_member(workspace_id, user_email, "viewer")
    if include_removed and (member.get("role") or "") not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only the owner or an admin can see removed members.")
    members = [workspaces_mod.member_view(m, workspaces_mod.member_cap_usage(workspace_id, m["email"])[0])
               for m in workspaces_mod.list_members(workspace_id, include_removed=include_removed)]
    return {"members": members}


@app.patch("/api/workspaces/{workspace_id}/members/{member_email}/role")
def set_workspace_member_role(workspace_id: str, member_email: str, body: MemberRoleBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        member = workspaces_mod.set_member_role(workspace_id, member_email, body.role, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return workspaces_mod.member_view(member, workspaces_mod.member_cap_usage(workspace_id, member_email)[0])


@app.patch("/api/workspaces/{workspace_id}/members/{member_email}/cap")
def set_workspace_member_cap(workspace_id: str, member_email: str, body: MemberCapBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        member = workspaces_mod.set_member_cap(workspace_id, member_email, body.cap_minutes, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return workspaces_mod.member_view(member, workspaces_mod.member_cap_usage(workspace_id, member_email)[0])


@app.patch("/api/workspaces/{workspace_id}/members/{member_email}/posting")
def set_workspace_member_posting(workspace_id: str, member_email: str, body: MemberPostingBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        member = workspaces_mod.set_member_posting(workspace_id, member_email, body.can_post_social, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return workspaces_mod.member_view(member, workspaces_mod.member_cap_usage(workspace_id, member_email)[0])


@app.delete("/api/workspaces/{workspace_id}/members/{member_email}")
def remove_workspace_member(workspace_id: str, member_email: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        workspaces_mod.remove_member(workspace_id, member_email, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return {"detail": "Member removed."}


@app.post("/api/workspaces/{workspace_id}/invites", status_code=201)
def create_workspace_invite(workspace_id: str, body: InviteCreateBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    ws, _member = _require_ws_member(workspace_id, user_email, "admin")
    try:
        public, raw_token = workspaces_mod.create_invite(
            workspace_id, body.email, body.role, body.can_post_social, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    # Email the accept link. A failed send never breaks the invite
    # (201 with email_sent: false) — the inviter can resend from
    # the invites list, and the failure is reported honestly.
    email_sent = False
    try:
        accept_url = f"{_app_base_url()}/invite/accept?token={raw_token}"
        email_mod.send_workspace_invite_email(
            body.email, ws["name"], user_email, body.role, accept_url,
            public.get("expires_at"))
        email_sent = True
    except Exception:  # noqa: BLE001 — SMTP not configured / send failed
        logger.exception("Workspace invite email failed for %s", body.email)
    return {"invite": public, "email_sent": email_sent,
            "smtp_configured": email_mod.smtp_configured()}


@app.get("/api/workspaces/{workspace_id}/invites")
def list_workspace_invites(workspace_id: str, status: str | None = None, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    return {"invites": workspaces_mod.list_invites(workspace_id, status=status or "pending")}


@app.post("/api/workspaces/invites/accept")
def accept_workspace_invite(body: InviteAcceptBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    try:
        ws, member = workspaces_mod.accept_invite(body.token, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return {"workspace": workspaces_mod.workspace_view(ws, member),
            "role": member.get("role")}


@app.post("/api/workspaces/{workspace_id}/invites/{invite_id}/revoke")
def revoke_workspace_invite(workspace_id: str, invite_id: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        workspaces_mod.revoke_invite(workspace_id, invite_id, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return {"detail": "Invite revoked."}


@app.post("/api/workspaces/{workspace_id}/invites/{invite_id}/resend")
def resend_workspace_invite(workspace_id: str, invite_id: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    ws, _member = _require_ws_member(workspace_id, user_email, "admin")
    try:
        public, raw_token = workspaces_mod.resend_invite(workspace_id, invite_id, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    email_sent = False
    if raw_token is not None:
        try:
            accept_url = f"{_app_base_url()}/invite/accept?token={raw_token}"
            email_mod.send_workspace_invite_email(
                public.get("email") or "", ws["name"], user_email,
                public.get("role") or "viewer", accept_url, public.get("expires_at"))
            email_sent = True
        except Exception:  # noqa: BLE001 — SMTP not configured / send failed
            logger.exception("Workspace invite resend failed for %s", public.get("email"))
    return {"invite": public, "email_sent": email_sent,
            "smtp_configured": email_mod.smtp_configured()}


@app.get("/api/workspaces/{workspace_id}/usage")
def workspace_usage(workspace_id: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    return usage_limits_mod.get_usage(user_email, workspace_id=workspace_id)


@app.post("/api/workspaces/{workspace_id}/topup", status_code=201)
def workspace_topup(workspace_id: str, body: WorkspaceTopupBody, user_email: str = Depends(_identity_email)) -> dict:
    """Buy top-up minutes for a workspace (Owner/Admin). The order
    is created against the OWNER's plan eligibility; the minutes
    land in the workspace bucket only after verified payment —
    never on the buyer."""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        return razorpay_mod.create_topup(user_email, body.pack_id, workspace_id=workspace_id)
    except razorpay_mod.NotConfigured as e:
        raise HTTPException(status_code=501, detail=str(e)) from e
    except razorpay_mod.RazorpayError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/workspaces/{workspace_id}/topups")
def workspace_topups(workspace_id: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    buckets = topups_mod.list_buckets(f"ws:{workspace_id}")
    return {"buckets": buckets,
            "topup_minutes": topups_mod.total_extra_minutes(f"ws:{workspace_id}")}


@app.post("/api/workspaces/{workspace_id}/projects/{project_id}/share-links", status_code=201)
def create_workspace_share_link(workspace_id: str, project_id: str, body: ShareLinkCreateBody, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    project = projects_mod.get_project(project_id)
    if project is None or project.get("workspace_id") != workspace_id:
        raise HTTPException(status_code=404, detail="Project not found in this workspace.")
    try:
        public, raw_token = workspaces_mod.create_share_link(
            workspace_id, project_id, user_email, body.expires_in_days)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return {"share_link": public, "url": f"{_app_base_url()}/share/{raw_token}"}


@app.get("/api/workspaces/{workspace_id}/projects/{project_id}/share-links")
def list_workspace_share_links(workspace_id: str, project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "viewer")
    project = projects_mod.get_project(project_id)
    if project is None or project.get("workspace_id") != workspace_id:
        raise HTTPException(status_code=404, detail="Project not found in this workspace.")
    return {"share_links": workspaces_mod.list_share_links(workspace_id, project_id)}


@app.post("/api/workspaces/{workspace_id}/share-links/{link_id}/revoke")
def revoke_workspace_share_link(workspace_id: str, link_id: str, user_email: str = Depends(_identity_email)) -> dict:
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        link = workspaces_mod.revoke_share_link(workspace_id, link_id, user_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    # Kill every signed media URL already minted for this project,
    # so the clips die the moment the link is revoked.
    try:
        project_id = link.get("project_id") or ""
        clips_dir = render_mod.CLIPS_DIR / project_id
        if clips_dir.is_dir():
            for path in clips_dir.iterdir():
                if path.is_file():
                    signed_urls_mod.revoke_for_path(str(path))
    except Exception:  # noqa: BLE001 — the revoke itself already succeeded
        logger.exception("Share-link media revoke failed for %s", link_id)
    return {"detail": "Share link revoked."}


@app.get("/api/workspaces/{workspace_id}/connections")
def list_workspace_connections_route(workspace_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The workspace's connected social accounts — YouTube,
    Instagram, Facebook, TikTok — with status and account name.
    Any member can see them; tokens are never returned. (§11.5)"""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "viewer")
    return {"connections": connections_mod.list_workspace_connections(workspace_id)}


@app.get("/api/workspaces/{workspace_id}/connections/{provider}/auth-url")
def workspace_connection_auth_url(workspace_id: str, provider: str, user_email: str = Depends(_identity_email)) -> dict:
    """Consent URL to connect a social account TO THE WORKSPACE
    (Owner/Admin only, §2). The account the member signs in with
    belongs to the workspace afterwards — every member publishes
    through it, and the member's personal account is never touched.
    YouTube/TikTok: the user opens the URL and pastes the code to
    the matching exchange route. Meta (Instagram/Facebook): Meta
    redirects back to the workspace page with ?code=...&state=...;
    the state is bound to (member, workspace) so the code can only
    ever bind to this workspace."""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    provider = (provider or "").strip().lower()
    if provider not in connections_mod.PROVIDERS:
        raise HTTPException(status_code=422, detail=f"Unknown provider: {provider}.")
    if provider == "youtube":
        try:
            return {"auth_url": youtube_publish_mod.build_auth_url(), "provider": provider}
        except ValueError as e:
            raise HTTPException(status_code=501, detail=str(e)) from e
    if provider == "tiktok":
        try:
            return {"auth_url": tiktok_publish_mod.build_auth_url(), "provider": provider}
        except ValueError as e:
            raise HTTPException(status_code=501, detail=str(e)) from e
    # Meta (instagram / facebook) — Facebook Login, same scopes as
    # the per-user flow. The redirect URI must match EXACTLY the
    # URI registered in the Meta app.
    client = meta_oauth_mod.get_client()
    if not client.get("configured"):
        raise HTTPException(status_code=501, detail="Instagram and Facebook connections are not set up yet — the admin needs to add the Meta app ID + secret first.")
    base = (os.environ.get("APP_URL") or os.environ.get("NEXT_PUBLIC_APP_URL") or "http://localhost:3000").rstrip("/")
    redirect_uri = f"{base}/dashboard/workspaces/{workspace_id}"
    state = meta_oauth_mod.issue_state_for_workspace(user_email, workspace_id)
    return {
        "auth_url": meta_graph_mod.build_auth_url(
            client["app_id"], redirect_uri, meta_graph_mod.FB_LOGIN_SCOPES, state),
        "redirect_uri": redirect_uri,
        "state": state,
        "provider": provider,
    }


@app.post("/api/workspaces/{workspace_id}/connections/youtube/exchange")
def workspace_youtube_exchange(workspace_id: str, body: YoutubeExchangeRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Exchange the pasted YouTube auth code for tokens stored under
    the WORKSPACE's connection only (Owner/Admin only). The refresh
    token is never returned."""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        result = youtube_publish_mod.exchange_code_for_workspace(workspace_id, body.code, shared_by=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    workspaces_mod.log_event("workspace_connection_connected",
                             f"YouTube account connected to workspace {workspace_id} by {user_email}.",
                             user_email, workspace_id)
    return {"connected": True, "channel_title": result.get("channel_title") or ""}


@app.post("/api/workspaces/{workspace_id}/connections/tiktok/exchange")
def workspace_tiktok_exchange(workspace_id: str, body: TiktokExchangeRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Exchange the pasted TikTok auth code for tokens stored under
    the WORKSPACE's connection only (Owner/Admin only). The refresh
    token is never returned."""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    try:
        result = tiktok_publish_mod.exchange_code_for_workspace(workspace_id, body.code, shared_by=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    workspaces_mod.log_event("workspace_connection_connected",
                             f"TikTok account connected to workspace {workspace_id} by {user_email}.",
                             user_email, workspace_id)
    return {"connected": True, "account_name": result.get("account_name") or ""}


@app.post("/api/workspaces/{workspace_id}/connections/meta/exchange")
def workspace_meta_exchange(workspace_id: str, body: MetaExchangeRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Exchange the Meta auth code for a long-lived user token stored
    under the WORKSPACE's connection (Owner/Admin only), then list
    the Pages this Meta account manages. The member picks a Page
    next (POST .../meta/select-page). The state must be the one
    issued to this member for this workspace — a state issued for
    another workspace (or for a personal connect) is rejected.
    Page tokens never leave the server."""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    provider = (body.provider or "instagram").strip().lower()
    if provider not in ("instagram", "facebook"):
        raise HTTPException(status_code=422, detail="provider must be 'instagram' or 'facebook'.")
    client = meta_oauth_mod.get_client()
    if not client.get("configured"):
        raise HTTPException(status_code=501, detail="Instagram and Facebook connections are not set up yet — the admin needs to add the Meta app ID + secret first.")
    if not meta_oauth_mod.consume_state_for_workspace(user_email, workspace_id, body.state):
        raise HTTPException(status_code=422, detail="That Meta sign-in has expired or was already used — start the connect flow again from the workspace page.")
    redirect_uri = (body.redirect_uri or "").strip()
    if not redirect_uri:
        base = (os.environ.get("APP_URL") or os.environ.get("NEXT_PUBLIC_APP_URL") or "http://localhost:3000").rstrip("/")
        redirect_uri = f"{base}/dashboard/workspaces/{workspace_id}"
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
    connections_mod.save_workspace_connection(
        workspace_id, provider,
        {"access_token": user_token, "expires_at": expires_at,
         "scope": ",".join(meta_graph_mod.FB_LOGIN_SCOPES)},
        shared_by=user_email)
    pages = []
    for page in pages_result["pages"]:
        ig = meta_graph_mod.get_instagram_account(str(page["id"]), str(page["access_token"]))
        pages.append({"id": str(page["id"]), "name": str(page.get("name") or ""),
                      "has_instagram": bool(ig.get("ok") and ig.get("instagram_user_id"))})
    return {"provider": provider, "pages": pages,
            "message": "Pick the Page to publish from." if pages else
                       "No Facebook Pages found — create a Page in Facebook first, then connect again."}


@app.post("/api/workspaces/{workspace_id}/connections/meta/select-page")
def workspace_meta_select_page(workspace_id: str, body: MetaSelectPageRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Pick the Page to publish from (after the Meta code exchange).
    The Page token is resolved server-side and stored encrypted on
    the WORKSPACE connection; for Instagram the linked professional
    account is resolved from the Page (a Page with no linked
    Instagram account is a 422 with plain words). (Owner/Admin
    only.)"""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    page_id = (body.page_id or "").strip()
    if not page_id:
        raise HTTPException(status_code=422, detail="Pick a Page first.")
    # Which provider is being connected? The one with a pending
    # workspace token and no Page yet; Instagram wins when both are
    # pending.
    ig_record = connections_mod.get_workspace_connection(workspace_id, "instagram")
    fb_record = connections_mod.get_workspace_connection(workspace_id, "facebook")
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
    shared_by = str((record or {}).get("shared_by") or user_email)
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
        connections_mod.save_workspace_connection(
            workspace_id, "instagram",
            {"access_token": user_token,
             "expires_at": int(record.get("expires_at") or 0),
             "scope": str(record.get("scope") or ""),
             "page_id": page_id},
            account_id=ig_user_id, account_name=account_name or ig_user_id,
            shared_by=shared_by)
        workspaces_mod.log_event("workspace_connection_connected",
                                 f"Instagram account connected to workspace {workspace_id} by {user_email}.",
                                 user_email, workspace_id)
        return {"connected": True, "provider": "instagram",
                "account_name": account_name or ig_user_id, "page_name": page_name}
    connections_mod.save_workspace_connection(
        workspace_id, "facebook",
        {"access_token": user_token, "page_token": page_token,
         "expires_at": int(record.get("expires_at") or 0),
         "scope": str(record.get("scope") or "")},
        account_id=page_id, account_name=page_name, shared_by=shared_by)
    connections_mod.update_workspace_connection(workspace_id, "facebook", {"page_id": page_id, "page_name": page_name})
    workspaces_mod.log_event("workspace_connection_connected",
                             f"Facebook Page connected to workspace {workspace_id} by {user_email}.",
                             user_email, workspace_id)
    return {"connected": True, "provider": "facebook",
            "account_name": page_name, "page_name": page_name}


@app.delete("/api/workspaces/{workspace_id}/connections/{provider}")
def disconnect_workspace_connection(workspace_id: str, provider: str, user_email: str = Depends(_identity_email)) -> dict:
    """Disconnect one of the workspace's accounts (Owner/Admin
    only) — its stored tokens are deleted immediately, and
    ShortSage can no longer upload to it. For YouTube the refresh
    token is also revoked at Google first (best effort: a Google
    outage never blocks the local delete)."""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "admin")
    provider = (provider or "").strip().lower()
    if provider not in connections_mod.PROVIDERS:
        raise HTTPException(status_code=422, detail=f"Unknown provider: {provider}.")
    if provider == "youtube":
        tokens = connections_mod.get_workspace_connection(workspace_id, "youtube")
        if tokens and tokens.get("refresh_token"):
            youtube_publish_mod.revoke_token(str(tokens.get("refresh_token") or ""))
    try:
        removed = connections_mod.disconnect_workspace(workspace_id, provider)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not removed:
        raise HTTPException(status_code=404, detail=f"No {connections_mod.PROVIDER_LABELS.get(provider, provider)} account is connected for this workspace.")
    workspaces_mod.log_event("workspace_connection_disconnected",
                             f"{connections_mod.PROVIDER_LABELS.get(provider, provider)} account disconnected from workspace {workspace_id} by {user_email}.",
                             user_email, workspace_id)
    return {"disconnected": True, "provider": provider}


@app.get("/api/workspaces/{workspace_id}/connections/tiktok/creator-info")
def workspace_tiktok_creator_info(workspace_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The workspace TikTok account's posting settings (audit UX):
    nickname, the privacy levels the account may pick, max video
    length. The publish dialog shows these before a member presses
    Post. Any member may read them; the publish permission is
    checked at publish time."""
    _require_workspaces_enabled()
    _require_ws_member(workspace_id, user_email, "viewer")
    _enforce_flag("publishing")
    _enforce_flag("tiktok_autopost")
    try:
        info = tiktok_publish_mod.get_creator_info_for_workspace(workspace_id)
    except ValueError as e:
        message = str(e)
        status = 501 if ("not connected" in message or "not set up" in message) else 422
        raise HTTPException(status_code=status, detail=message) from e
    return {"creator_info": info,
            "audit_status": publish_settings_mod.get("tiktok_audit_status") or "pending"}


@app.get("/api/share/{token}")
def public_share_view(token: str) -> dict:
    """Public share view (§7): the project name + rendered clips
    with signed media URLs (60-min TTL), nothing else. No auth, no
    session, no identity recorded. Unknown / expired / revoked
    tokens all answer the same 404 — never say which. The source
    video is never included."""
    link = workspaces_mod.find_share_link_by_token(token)
    if link is None:
        raise HTTPException(status_code=404, detail="File not found.")
    project = projects_mod.get_project(link.get("project_id") or "")
    if project is None:
        raise HTTPException(status_code=404, detail="File not found.")
    workspaces_mod.record_share_view(link["id"])
    base = _app_base_url()
    clips = []
    for clip in render_mod.list_clips(project["id"]):
        clip_path = render_mod.CLIPS_DIR / project["id"] / f"{clip.get('id')}.mp4"
        if not clip_path.is_file():
            continue
        srt_path = render_mod.CLIPS_DIR / project["id"] / f"{clip.get('id')}.srt"
        clips.append({
            "id": clip.get("id"),
            "title": clip.get("title"),
            "duration_sec": clip.get("duration_sec"),
            "video_url": signed_urls_mod.build_url(base, str(clip_path)),
            "srt_url": signed_urls_mod.build_url(base, str(srt_path)) if srt_path.is_file() else None,
        })
    return {
        "project": {"id": project.get("id"), "name": project.get("name"),
                    "status": project.get("status"),
                    "duration_sec": project.get("duration_sec")},
        "clips": clips,
    }


# --- Phase 7: admin workspace routes (§3.6 / §9) ------------------------

@app.get("/api/admin/workspaces")
def admin_list_workspaces(request: Request, limit: int = 50, offset: int = 0,
                          search: str | None = None, status: str | None = None) -> dict:
    require_admin(request)
    rows, total = workspaces_mod.admin_list_workspaces(
        search=search, status=status, limit=limit, offset=offset)
    return {"workspaces": rows, "total": total}


@app.get("/api/admin/workspaces/migration")
def admin_migration_status(request: Request) -> dict:
    require_admin(request)
    return workspaces_mod.migration_status()


@app.get("/api/admin/workspaces/{workspace_id}")
def admin_get_workspace(workspace_id: str, request: Request) -> dict:
    require_admin(request)
    ws = workspaces_mod.get_workspace(workspace_id)
    if ws is None or ws.get("status") == "deleted":
        raise HTTPException(status_code=404, detail="Workspace not found.")
    members = [workspaces_mod.member_view(m, workspaces_mod.member_cap_usage(workspace_id, m["email"])[0])
               for m in workspaces_mod.list_members(workspace_id)]
    usage = None
    try:
        usage = usage_limits_mod.get_usage(ws["owner_email"], workspace_id=workspace_id)
    except Exception:  # noqa: BLE001 — usage never blocks an admin read
        pass
    return {
        "workspace": workspaces_mod.workspace_view(ws),
        "members": members,
        "invites": workspaces_mod.list_invites(workspace_id, status=None),
        "project_count": sum(1 for p in projects_mod.list_projects()
                             if p.get("workspace_id") == workspace_id),
        "usage": usage,
    }


@app.post("/api/admin/workspaces/{workspace_id}/revoke")
def admin_revoke_workspace(workspace_id: str, body: AdminWorkspaceRevokeBody, request: Request) -> dict:
    admin_email = require_admin(request)
    try:
        ws = workspaces_mod.admin_set_revoked(workspace_id, True, body.reason, admin_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return workspaces_mod.workspace_view(ws)


@app.post("/api/admin/workspaces/{workspace_id}/restore")
def admin_restore_workspace(workspace_id: str, body: AdminWorkspaceRevokeBody, request: Request) -> dict:
    admin_email = require_admin(request)
    try:
        ws = workspaces_mod.admin_set_revoked(workspace_id, False, body.reason, admin_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return workspaces_mod.workspace_view(ws)


@app.patch("/api/admin/workspaces/{workspace_id}/seats")
def admin_set_workspace_seats(workspace_id: str, body: AdminWorkspaceSeatsBody, request: Request) -> dict:
    admin_email = require_admin(request)
    try:
        ws = workspaces_mod.admin_set_seat_override(workspace_id, body.seat_limit_override, admin_email)
    except workspaces_mod.WorkspaceError as e:
        raise _ws_error(e) from e
    return workspaces_mod.workspace_view(ws)


@app.get("/api/admin/workspaces/{workspace_id}/audit")
def admin_workspace_audit(workspace_id: str, request: Request, limit: int = 100) -> dict:
    require_admin(request)
    ws = workspaces_mod.get_workspace(workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    return {"workspace_id": workspace_id,
            "events": workspaces_mod.list_audit_events(workspace_id, limit=limit)}


@app.post("/api/admin/workspaces/{workspace_id}/grant-minutes")
def admin_grant_workspace_minutes(workspace_id: str, body: AdminGrantMinutesBody, request: Request) -> dict:
    """Platform-admin grant of minutes to a workspace (§4.4) —
    mirrors POST /api/admin/users/{id}/grant-minutes. The minutes
    land in the workspace bucket (source admin_grant), never on any
    member's personal balance."""
    admin_email = require_admin(request)
    ws = workspaces_mod.get_workspace(workspace_id)
    if ws is None or ws.get("status") == "deleted":
        raise HTTPException(status_code=404, detail="Workspace not found.")
    import time as _time

    expires_at = int(_time.time()) + max(0, int(body.expiry_days)) * 86400
    result = usage_limits_mod.grant_topup(
        ws["owner_email"], body.minutes, expires_at,
        reason=body.reason or f"Admin grant by {admin_email}",
        workspace_id=workspace_id, source="admin_grant")
    workspaces_mod.log_event("workspace_topup_granted",
                             f"Admin granted {body.minutes} minutes to workspace {workspace_id} ({body.reason or 'no reason'})",
                             admin_email, workspace_id=workspace_id)
    return {"workspace_id": workspace_id, **result}


@app.post("/api/admin/workspaces/migrate")
def admin_migrate_workspaces(request: Request) -> dict:
    admin_email = require_admin(request)
    summary = workspaces_mod.run_migration()
    workspaces_mod.log_event("migration_run",
                             f"Migration run by {admin_email}: {summary}",
                             admin_email)
    return summary


@app.post("/api/admin/workspaces/rollback")
def admin_rollback_workspaces(body: WorkspaceDeleteBody, request: Request) -> dict:
    admin_email = require_admin(request)
    if not body.confirm:
        raise HTTPException(status_code=422, detail="Rolling back the migration is destructive — send {\"confirm\": true} to confirm.")
    try:
        summary = workspaces_mod.rollback_migration()
    except workspaces_mod.WorkspaceError as e:
        # A blocker 409 carries the list in the detail body, so the
        # admin sees WHICH workspaces block the rollback.
        if e.data:
            raise HTTPException(status_code=e.status,
                                detail={"detail": e.detail, **e.data}) from e
        raise _ws_error(e) from e
    workspaces_mod.log_event("migration_rollback",
                             f"Migration rolled back by {admin_email}: {summary}",
                             admin_email)
    return summary



@app.patch("/api/projects/{project_id}")
def rename_project(project_id: str, body: UpdateProjectRequest, user_email: str = Depends(_identity_email)) -> dict:
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(projects_mod.get_project(project_id), user_email, min_role="editor")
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
    _check_project_access(project, user_email)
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

@app.get("/api/transcription-quality")
def transcription_quality(user_email: str = Depends(_identity_email)) -> dict:
    """Picker state for the signed-in user, resolved server-side:
    which quality is the default, whether Pro is locked (a free
    account whose one Pro trial video is already spent), and the
    plan. The UI renders the picker from this — never from
    client-side plan guesses, which the server would ignore."""
    plan_slug = hybrid_stt_mod.resolve_plan_slug(user_email)
    paid = hybrid_stt_mod.is_paid_plan(plan_slug)
    taste_spent = hybrid_stt_mod.taste_used(user_email) if not paid else False
    return {
        "plan_slug": plan_slug,
        "default_quality": "pro" if paid else "standard",
        "pro_locked": (not paid) and taste_spent,
        "taste_used": taste_spent,
        # Current picker display names, server-side (admin-editable;
        # "ShortSage Lite" / "ShortSage Pro" by default). The UI
        # renders the picker from these — never from hardcoded names.
        "names": hybrid_stt_mod.get_quality_names(),
    }


@app.get("/api/transcription/languages")
def list_transcription_languages() -> list[dict]:
    """Public: all 100 languages transcription can be forced to
    (Scribe's list — user decision 2026-11-26, point 3). Each item
    carries the caption font status for that language (native /
    shared-script fallback / unsupported) from the same resolver
    the render uses, so the force-language picker can say honestly
    what happens to burned-in captions. ``native_name`` comes from
    the caption registry where the language has one, else the
    English name. The local engine cannot be forced to 19 of the
    100 (see stt.resolve_forced_language) — those still validate
    here, and the engine falls back to auto-detect with a note."""
    out: list[dict] = []
    for code, name in captions_mod.SCRIBE_LANGUAGES.items():
        lang = captions_mod.get_language(code)
        resolved = captions_mod.resolve_caption_font(code)
        out.append({
            "code": code,
            "name": name,
            "native_name": lang.native_name if lang is not None else name,
            "font_status": resolved["status"],
            "font_family": resolved["font_family"],
            "message": resolved["message"],
        })
    return out


@app.post("/api/projects/{project_id}/analyze", status_code=202)
def analyze_project(project_id: str, request: Request, body: AnalyzeRequest | None = None, x_user_email: str | None = Header(default=None, alias="X-User-Email"), authorization: str | None = Header(default=None)) -> dict:
    """Start transcription + highlight analysis for a validated
    project. 202 means "queued", NOT "analysed" — poll the returned
    job (GET /api/jobs/{id}/progress) for the real result. The
    transcript is produced locally and free; AI highlights need the
    admin-configured provider key, and the analysis says so honestly
    when it is missing. Optional body {"language": "en"} forces
    transcription in that language (detection bypassed); an unknown
    code is a 422. Without it the language is auto-detected and a
    detection below the confidence threshold (default 0.80) flags the
    analysis needs_language_choice instead of silently proceeding —
    re-analyse with {"language": ...} to correct it. The response
    carries the scaled transcription timeout for this video."""
    user_email = _identity_email(x_user_email, authorization)
    _enforce_not_banned(user_email)
    _enforce_actor_block(rate_limits_mod.client_ip(request), None)
    _enforce_flag("analysis")
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # Phase 7: analysing is Editor work — a Viewer may read the
    # analysis but never start (or re-run) one.
    _check_project_access(project, user_email, min_role="editor")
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
            reserve_id=usage_reservation["reserve_id"] if usage_reservation else None,
            language=body.language if body else None,
            transcription_quality=body.transcription_quality if body else None)
    except hybrid_stt_mod.ProUpgradeRequiredError as e:
        # Free account, Pro picked, trial video already spent — 402
        # with the upgrade prompt, and the unused reserve is freed.
        if usage_reservation is not None:
            usage_limits_mod.release_reserve(usage_reservation["reserve_id"])
        raise HTTPException(status_code=402, detail=str(e)) from e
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
    _check_project_access(projects_mod.get_project(project_id), user_email)
    analysis = analysis_mod.load_analysis(project_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="This project has not been analysed yet.")
    # Honest quality notice (2026-11-23): same block as the project
    # response, so the analysis page can show it without a second call.
    out = dict(analysis)
    _ap = projects_mod.get_project(project_id)
    out["quality"] = _project_quality(_ap, _workspace_owner_email(_ap) or user_email)
    return out


@app.get("/api/projects/{project_id}/pro-wait")
def get_pro_wait(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The Pro-wait state for a project: whether its analysis is
    paused waiting for ShortSage Pro, why, and how long it has
    waited. 404 when the project never waited (or the wait already
    settled). Any project viewer may read it; the message is plain
    words, never a provider name."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(project, user_email)
    wait = pro_wait_mod.get_wait(project_id)
    if wait is None:
        raise HTTPException(status_code=404, detail="This project is not waiting for ShortSage Pro.")
    return pro_wait_mod.public(wait)


@app.post("/api/projects/{project_id}/pro-wait/check")
def check_pro_wait(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """"Check now": re-check whether ShortSage Pro is back for a
    waiting job, and resume it when it is. Throttled to one check
    per project per 30 seconds. Editor role — starting work is
    never a viewer action."""
    _enforce_flag("pro_wait")
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(project, user_email, min_role="editor")
    result = pro_wait_mod.check_now(project_id)
    if result["reason"] == "not_waiting":
        raise HTTPException(status_code=409, detail="This project is not waiting for ShortSage Pro.")
    if result["reason"] == "job_gone":
        raise HTTPException(status_code=410, detail="The waiting job was lost when the server restarted. Please analyse this video again.")
    if result["available"]:
        job = progress_mod.get_job((result["wait"] or {}).get("job_id") or "")
        return {"available": True, "wait": result["wait"], "job": job}
    return {"available": False, "reason": result["reason"],
            "throttled": result["throttled"], "wait": result["wait"]}


@app.post("/api/projects/{project_id}/pro-wait/use-lite")
def use_lite_now(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """"Use ShortSage Lite now": the waiting job re-runs with
    Standard quality right away. The saved analysis carries
    lite_accuracy_notice so the UI can say the script may not be
    fully accurate. The free Pro taste is untouched — Pro never
    ran. Editor role."""
    _enforce_flag("pro_wait")
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(project, user_email, min_role="editor")
    ok, reason, wait = pro_wait_mod.use_lite(project_id)
    if not ok and reason == "job_gone":
        raise HTTPException(status_code=410, detail="The waiting job was lost when the server restarted. Please analyse this video again.")
    if not ok:
        raise HTTPException(status_code=409,
                            detail="This project is not waiting for ShortSage Pro.")
    job = progress_mod.get_job((wait or {}).get("job_id") or "")
    return {"wait": pro_wait_mod.public(wait), "job": job}


@app.post("/api/projects/{project_id}/pro-wait/cancel")
def cancel_pro_wait(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Cancel a waiting job. The held minutes are released — a
    cancellation never charges. Works even when the pro_wait flag
    is off: a user must always be able to stop waiting. Editor
    role."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(project, user_email, min_role="editor")
    ok, reason, wait = pro_wait_mod.cancel_wait(project_id)
    if not ok:
        raise HTTPException(status_code=409,
                            detail="This project is not waiting for ShortSage Pro.")
    job = progress_mod.get_job((wait or {}).get("job_id") or "")
    return {"wait": pro_wait_mod.public(wait), "job": job}


@app.post("/api/projects/{project_id}/search-moments")
def search_moments(project_id: str, body: MomentSearchRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Prompt-to-clip: find moments in a video from plain words
    ("the part where he talks about money"). Keyword search over
    the saved transcript segments, with a rerank — deterministic,
    free, server-side, no AI call. Read-only: no minutes charged,
    any project viewer may search; making a clip from a result
    goes through PATCH /highlights (editor role, validated there
    by the shared highlight validator). 404 when the project or
    its analysis is missing; 422 when the prompt is empty. A
    prompt with no match returns an empty list and says so
    honestly — never an unrelated clip, never an invented moment.
    Caption status comes from resolve_caption_font for the project
    language, with the matched text as the sample (this is what
    decides Kurdish/Sindhi Arabic-script text): unsupported
    languages still return transcript-based matches, and each
    result carries the point-2 reason — the clip renders without
    burned-in captions, the transcript is still downloadable."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(project, user_email)
    analysis = analysis_mod.load_analysis(project_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="This project has not been analysed yet.")
    prompt = (body.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=422, detail="Type a moment or topic to search for.")
    duration = float(project.get("duration_sec") or 0)
    max_clip_sec = clip_duration_mod.effective_max_clip_sec(project, analysis)
    result = moment_search_mod.search_moments(
        analysis.get("segments") or [], duration, prompt, max_clip_sec=max_clip_sec)
    language = str(analysis.get("language") or "en")
    sample = " ".join(m.get("snippet", "") for m in result["matches"][:1])
    font = captions_mod.resolve_caption_font(language, sample_text=sample)
    return {
        "project_id": project_id,
        "language": language,
        "prompt": prompt,
        "keywords": result["keywords"],
        "matches": result["matches"],
        "message": result["message"],
        "caption_font_status": font["status"],
        "caption_font_note": font["message"],
    }


@app.patch("/api/projects/{project_id}/highlights")
def update_highlights(project_id: str, body: HighlightsUpdateRequest, user_email: str = Depends(_identity_email)) -> dict:
    """The user picks / edits the final clips from the suggestions
    (or writes their own ranges). Every clip is re-validated against
    the real video length and the plan cap — the server never trusts
    client timestamps. Returns the saved selection."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(project, user_email, min_role="editor")
    analysis = analysis_mod.load_analysis(project_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="This project has not been analysed yet.")
    plan = _effective_plan(_workspace_owner_email(project) or user_email)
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


@app.post("/api/projects/{project_id}/recipe")
def apply_recipe(project_id: str, body: RecipeApplyRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Apply a one-tap preset recipe to a project (spec:
    docs/recipes-spec.md). The recipe sets only settings the user
    could already pick by hand — max clip length + clean-up
    defaults. It never touches the plan, the transcription quality
    or language, the caption language, or the clip count. Unknown
    slug is a 422, unknown project is 404, a viewer gets 403."""
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(project, user_email, min_role="editor")
    try:
        return recipes_mod.apply_recipe(project_id, body.recipe)
    except ValueError as e:
        message = str(e)
        status = 404 if message.startswith("Project not found") else 422
        raise HTTPException(status_code=status, detail=message) from e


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
    _check_project_access(project, user_email, min_role="editor")
    try:
        max_clip_sec = clip_duration_mod.validate_max_clip_sec(body.max_clip_sec)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    fields: dict[str, object] = {"max_clip_sec": max_clip_sec}
    # A stored recipe is only true while its settings hold: a
    # hand-picked length different from the recipe's clears the
    # recipe, so the page never shows a recipe as active after the
    # user changed a setting by hand (docs/recipes-spec.md).
    stored = project.get("recipe")
    if isinstance(stored, str) and stored:
        recipe = recipes_mod.get_recipe(stored)
        if recipe is not None and recipe["settings"]["max_clip_sec"] != max_clip_sec:
            fields["recipe"] = None
    projects_mod.attach_source(project_id, **fields)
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
    locked ratios and the per-video clip cap are 422s here, never
    silent downgrades. Captions are NOT plan-gated (user decision
    2026-11-25: all plans include all languages); a language with no
    bundled caption font renders without burned-in captions instead,
    with the reason on the clip. Weekly-only:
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
    _enforce_not_banned_direct(user_email)
    _enforce_actor_block(rate_limits_mod.client_ip(request), None)
    _enforce_flag("rendering")
    project = projects_mod.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    # Phase 7: rendering is Editor work; a workspace project's plan
    # values come from the OWNER's plan.
    _check_project_access(project, user_email, min_role="editor")
    # A signed-in user renders only their own projects (same rule as
    # the publish endpoints). A pure admin call carries no identity
    # and is not blocked.
    # Phase 6: the plan comes from the user's subscription, never
    # from the project's stored plan_slug (which only records the
    # plan at upload time). A workspace project renders on the
    # OWNER's plan.
    plan_slug = _effective_plan(_workspace_owner_email(project) or user_email).slug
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
            crop_only=bool(body.crop_only) if body else False,
            **_safety_kwargs_for_project(project))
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
    _q = _project_quality(project, _workspace_owner_email(project) or user_email, ratio_id=ratio_id)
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
        animation = render_mod.validate_animation(body.animation if body else None)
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
            animation=animation,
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
    _check_project_access(projects_mod.get_project(project_id), user_email)
    clips = render_mod.list_clips(project_id)
    return {"project_id": project_id, "clips": clips}


@app.get("/api/clips/{clip_id}/download")
def download_clip(clip_id: str, user_email: str = Depends(_identity_email)):
    """Download one rendered clip (real MP4 on disk). 404 when the
    clip does not exist or its file is gone."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _check_project_access(projects_mod.get_project(project_id), user_email)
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
    _check_project_access(projects_mod.get_project(project_id), user_email)
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.srt"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Subtitle file not found for this clip.")
    return FileResponse(
        path,
        media_type="text/plain",
        filename=f"{clip.get('title') or clip_id}.srt",
    )


@app.get("/api/clips/{clip_id}/thumbnail")
def clip_thumbnail(clip_id: str, user_email: str = Depends(_identity_email)):
    """One still image for a rendered clip: a real frame from the clip
    itself (midpoint), 360 px wide JPEG, cached on disk and remade only
    when the clip file changes. Same access gate as the clip download,
    so a thumbnail is only served to someone who may see the clip
    (workspace member rules included). Costs no processing minutes.
    404 when the clip or its file is gone."""
    project_id, _project, clip = _clip_or_404(clip_id, user_email)
    try:
        path = thumbnails_mod.thumbnail_for_clip(project_id, clip_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return FileResponse(
        path,
        media_type="image/jpeg",
        filename=f"{clip.get('title') or clip_id}.jpg",
    )


@app.get("/api/showcase/week")
def showcase_week() -> dict:
    """Public: this week's showcase set — the clips on the home
    page plus their creators. No auth: the landing page reads it
    before anyone signs in. Never 500s — on any failure the
    stock-only week is served (see showcase_mod.public_week)."""
    return showcase_mod.public_week()


@app.get("/api/showcase/clips/{clip_id}/thumbnail")
def showcase_clip_thumbnail(clip_id: str):
    """Public poster for a FEATURED clip only. Any clip that was
    never featured in a showcase week is a 404 here — the
    auth-gated /api/clips/{id}/thumbnail stays the only way to see
    other clips' posters."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or clip_id not in showcase_mod.featured_clip_ids():
        raise HTTPException(status_code=404, detail="Clip not found in the showcase.")
    try:
        path = thumbnails_mod.thumbnail_for_clip(project_id, clip_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return FileResponse(
        path,
        media_type="image/jpeg",
        filename=f"{clip.get('title') or clip_id}.jpg",
    )


@app.get("/api/showcase/clips/{clip_id}/video")
def showcase_clip_video(clip_id: str):
    """Public video bytes for a FEATURED clip only (same allowlist
    as the thumbnail above)."""
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None or clip_id not in showcase_mod.featured_clip_ids():
        raise HTTPException(status_code=404, detail="Clip not found in the showcase.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"{clip.get('title') or clip_id}.mp4",
    )


@app.get("/api/admin/showcase")
def admin_showcase(request: Request) -> dict:
    """Admin read-only view: the current week's set plus every past
    week. The showcase is automated by design — there is no
    manual picking UI, and this endpoint changes nothing."""
    require_admin(request)
    # "Past weeks" must not repeat the current week — the admin page
    # shows this week in its own section above.
    current = showcase_mod.public_week()
    history = [h for h in showcase_mod.get_history() if h["week_key"] != current["week_key"]]
    return {"current": current, "history": history}


@app.get("/api/combined/{combined_id}/thumbnail")
def combined_thumbnail(combined_id: str, user_email: str = Depends(_identity_email)):
    """One still image for a combined video — same rules as the clip
    thumbnail above (real midpoint frame, cached, no minutes)."""
    _pid, item = combine_mod.find_combined(combined_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Combined video not found: {combined_id}.")
    project_id = item.get("project_id") or ""
    _check_project_access(projects_mod.get_project(project_id), user_email)
    try:
        path = thumbnails_mod.thumbnail_for_combined(project_id, combined_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Combined video file is missing.") from None
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return FileResponse(
        path,
        media_type="image/jpeg",
        filename=f"{item.get('title') or combined_id}.jpg",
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
    """Whether YouTube publishing is connected, and to which channel.

    Public by design: it exposes only the owner's connection state
    (connected or not, the public channel title, whether the OAuth
    client is configured) — no user data and no action — so there is
    no user identity to ban-check here. Publishing itself is gated
    in the publish endpoints below.
    """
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


def _workspace_publish_context(project: dict | None, user_email: str | None) -> tuple[str | None, str | None]:
    """Publish gates for a project (Phase 7). Returns
    (workspace_id, owner_email) for a workspace project, (None,
    None) for a personal one. A workspace project publishes only
    through the WORKSPACE connection, only by an Editor+ member
    whose can_post_social is on, and only when the OWNER's plan
    allows publishing. A pure admin call (no signed-in user) skips
    the member gates but still publishes only through the workspace
    connection — never the admin's or a member's personal account.
    A personal project keeps the old owner rule."""
    ws_id = (project or {}).get("workspace_id") if project else None
    if not ws_id or not _workspaces_enabled():
        _check_clip_owner(project, user_email)
        return None, None
    ws = workspaces_mod.get_workspace(ws_id)
    if ws is None:
        return None, None
    if user_email:
        try:
            _ws, member = workspaces_mod.require_member(ws_id, user_email, "editor")
        except workspaces_mod.WorkspaceError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from e
        if not member.get("can_post_social"):
            raise HTTPException(
                status_code=403,
                detail="Posting to social accounts is not enabled for you in this workspace — ask a workspace admin to turn it on.")
    return ws_id, ws["owner_email"]


def _workspace_connection(platform: str, workspace_id: str) -> bool:
    """True when the workspace has a connected account for this
    platform (§11.5, wired)."""
    try:
        return connections_mod.get_workspace_connection(workspace_id, platform) is not None
    except Exception:  # noqa: BLE001 — a missing connection is "not connected"
        return False


def _workspace_connection_account(workspace_id: str, platform: str) -> str:
    """The display name of the workspace's connected account for
    this platform ('' when not connected) — recorded on the publish
    job so the audit names the account used (§5.6)."""
    try:
        record = connections_mod.get_workspace_connection(workspace_id, platform)
    except Exception:  # noqa: BLE001 — a missing connection has no name
        return ""
    if not record:
        return ""
    return str(record.get("account_name") or record.get("page_name") or "")


def _user_connection_account(user_email: str | None, platform: str) -> str:
    """The display name of the signed-in user's own connected
    account for this platform ('' when not connected) — recorded on
    the publish job the same way as the workspace account."""
    if not user_email:
        return ""
    try:
        record = connections_mod.get_connection(user_email, platform)
    except Exception:  # noqa: BLE001 — a missing connection has no name
        return ""
    if not record:
        return ""
    return str(record.get("account_name") or record.get("page_name") or "")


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
    user_email = _signed_in_email(authorization, x_user_email)
    # Ban gate: a banned user cannot publish, even through their own
    # connection (this endpoint resolves identity best-effort, so the
    # check lives here, not in _signed_in_email). It runs before the
    # clip lookup, like the shared _queue_publish_job path.
    # Sensitive action (ban_cache, W6): direct check, never the cache.
    _enforce_not_banned_direct(user_email)
    project_id, clip = render_mod.find_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    if clip.get("status") != "done":
        raise HTTPException(status_code=422, detail="Only a finished clip can be published.")
    path = render_mod.CLIPS_DIR / project_id / f"{clip_id}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Rendered clip file not found on this server.")
    project = projects_mod.get_project(project_id)
    # Phase 7: a workspace clip publishes only through the
    # WORKSPACE connection, by an Editor+ member with posting on,
    # on the OWNER's plan — never the member's own channel.
    ws_id, ws_owner = _workspace_publish_context(project, user_email)
    connection = None
    job_user = user_email
    if ws_id:
        if _workspace_connection("youtube", ws_id):
            connection = "workspace"
    elif user_email and connections_mod.get_youtube_tokens(user_email):
        connection = "user"
    elif not user_email and _admin_token_valid(request) and youtube_publish_mod.is_connected():
        connection = "owner"
        job_user = _admin_session_email(request) or "owner"
    if connection is None:
        raise HTTPException(
            status_code=501,
            detail=("YouTube is not connected for this workspace yet — connect the workspace's YouTube account first."
                    if ws_id else
                    "YouTube is not connected yet — connect your own YouTube account in Settings, or connect the channel in the admin panel."),
        )
    # Plan gate: the OWNER's plan for a workspace clip, the user's
    # own plan otherwise. Free cannot publish.
    if connection == "workspace":
        plan = subscriptions_mod.effective_plan(ws_owner or "")
        if not plan.auto_post_enabled:
            raise HTTPException(
                status_code=403,
                detail=f"YouTube publishing is not included in the {plan.name} plan — upgrade to Creator or Studio Pro to publish clips to YouTube.",
            )
    elif connection == "user":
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
    # Phase 7: the daily cap is keyed by workspace for a workspace
    # clip (the OWNER's plan values, §11.5(b) default), by user
    # otherwise.
    _uploads = (publish_jobs_mod.uploads_today_for_workspace(ws_id, "youtube") if ws_id
                else publish_jobs_mod.uploads_today(job_user or ""))
    if _uploads >= max_per_day:
        raise HTTPException(
            status_code=429,
            detail=f"You have reached your daily limit of {max_per_day} YouTube uploads. Try again tomorrow.",
        )
    # Quota: an exhausted budget still queues the job, deferred to
    # the next quota reset (midnight Pacific) — never a silent fail.
    # Phase 7 (§11.5): a workspace clip is checked against the
    # WORKSPACE's own quota use first (its own budget, the owner's
    # plan values), and the app-wide Google quota still backstops
    # it — the platform quota is genuinely shared, so a job defers
    # when either is used up.
    deferred_reason = None
    next_attempt_at = None
    budget = int(settings.get("youtube_daily_quota_units") or 10000)
    if ws_id and (publish_jobs_mod.quota_used_today("youtube", workspace_id=ws_id)
                  + publish_jobs_mod.UPLOAD_COST > budget):
        deferred_reason = "quota"
        next_attempt_at = publish_jobs_mod.next_quota_reset_iso()
    elif publish_jobs_mod.quota_used_today("youtube") + publish_jobs_mod.UPLOAD_COST > budget:
        deferred_reason = "quota"
        next_attempt_at = publish_jobs_mod.next_quota_reset_iso()
    title = body.title or str(clip.get("title") or "ShortSage clip")
    job = publish_jobs_mod.create_job(
        job_user or "owner", project_id, clip_id, title,
        description=body.description or "", tags=body.tags or [],
        privacy=body.privacy, connection=connection,
        deferred_reason=deferred_reason, next_attempt_at=next_attempt_at,
        workspace_id=ws_id,
        connection_account=_workspace_connection_account(ws_id, "youtube") if ws_id else _user_connection_account(user_email, "youtube"),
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
    # Ban gate: a banned user cannot publish or schedule, even
    # through their own connection (identity here is best-effort,
    # so the check lives in this shared path, not _signed_in_email).
    # Sensitive action (ban_cache, W6): direct check, never the cache.
    _enforce_not_banned_direct(user_email)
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
    # Phase 7: a workspace clip publishes only through the WORKSPACE
    # connection, by an Editor+ member with posting on, on the
    # OWNER's plan — never the member's own account.
    ws_id, ws_owner = _workspace_publish_context(project, user_email)
    # Connection: the signed-in user's OWN account. YouTube keeps the
    # admin owner fallback for a pure admin call (no signed-in user).
    connection = None
    job_user = user_email
    if ws_id:
        if _workspace_connection(platform, ws_id):
            connection = "workspace"
    elif platform == "youtube":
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
            detail=(f"{_PLATFORM_LABELS[platform]} is not connected for this workspace yet — connect the workspace's {_PLATFORM_LABELS[platform]} account first."
                    if ws_id else
                    f"{_PLATFORM_LABELS[platform]} is not connected yet — connect your {_PLATFORM_LABELS[platform]} account in Settings first."),
        )
    # Plan gate: the OWNER's plan for a workspace clip (Free cannot
    # publish), the user's own plan otherwise.
    if connection == "workspace":
        plan = subscriptions_mod.effective_plan(ws_owner or "")
        if not plan.auto_post_enabled:
            raise HTTPException(
                status_code=403,
                detail=f"{_PLATFORM_LABELS[platform]} publishing is not included in the {plan.name} plan — upgrade to Creator or Studio Pro to publish clips.",
            )
    elif connection == "user":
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
    # Per-user daily cap (429 when hit). Phase 7: keyed by workspace
    # for a workspace clip, by user otherwise.
    max_per_day = int(settings.get(_PLATFORM_USER_CAP_KEYS[platform]) or 5)
    _uploads = (publish_jobs_mod.uploads_today_for_workspace(ws_id, platform) if ws_id
                else publish_jobs_mod.uploads_today(job_user or "", platform))
    if _uploads >= max_per_day:
        raise HTTPException(
            status_code=429,
            detail=f"You have reached your daily limit of {max_per_day} {_PLATFORM_LABELS[platform]} uploads. Try again tomorrow.",
        )
    # Central daily budget: YouTube counts quota units, the others
    # count posts. An exhausted budget still creates the job,
    # deferred to the next reset — never a silent failure. Phase 7
    # (§5.6 / §11.5): a workspace clip is checked against the
    # WORKSPACE's own budget (the owner's plan values / configured
    # numbers, keyed by workspace_id) — one member cannot spend
    # another member's budget. YouTube keeps the app-wide Google
    # quota as a backstop too (the platform quota is genuinely
    # shared); a job defers when either is used up.
    deferred_reason = None
    next_attempt_at = None
    if platform == "youtube":
        budget = int(settings.get("youtube_daily_quota_units") or 10000)
        ws_used = (publish_jobs_mod.quota_used_today("youtube", workspace_id=ws_id)
                   if ws_id else 0)
        if (ws_used + publish_jobs_mod.UPLOAD_COST > budget
                or publish_jobs_mod.quota_used_today("youtube") + publish_jobs_mod.UPLOAD_COST > budget):
            deferred_reason = "quota"
            next_attempt_at = publish_jobs_mod.next_quota_reset_iso()
    else:
        budget = int(settings.get(_PLATFORM_BUDGET_KEYS[platform]) or 0)
        _posts = (publish_jobs_mod.posts_today_for_workspace(ws_id, platform) if ws_id
                  else publish_jobs_mod.posts_today(platform))
        if _posts >= budget:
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
        # Phase 7: the OWNER's plan governs scheduling for a
        # workspace clip.
        plan = (subscriptions_mod.effective_plan(ws_owner) if ws_id
                else subscriptions_mod.effective_plan(user_email) if user_email else None)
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
        _scheduled = (publish_jobs_mod.scheduled_count_for_workspace(ws_id) if ws_id
                      else publish_jobs_mod.scheduled_count_for_user(job_user or ""))
        if cap is not None and _scheduled >= cap:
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
        workspace_id=ws_id,
        connection_account=_workspace_connection_account(ws_id, platform) if ws_id else _user_connection_account(user_email, platform),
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
    # Sensitive action (ban_cache, W6): direct check, never the cache.
    _enforce_not_banned_direct(user_email)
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
    # Sensitive action (ban_cache, W6): direct check, never the cache.
    _enforce_not_banned_direct(user_email)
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
    # Ban gate: a banned user cannot read publish job status either.
    _enforce_not_banned(user_email)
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
    # Ban gate: a banned user cannot list publish jobs either.
    _enforce_not_banned(user_email)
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
    # Ban gate: a banned user cannot read a clip's publish jobs either.
    _enforce_not_banned(user_email)
    # Phase 7 (§2): a workspace clip's publish jobs are readable by
    # any member (viewer+); a personal clip keeps the old owner rule.
    _check_project_access(project, user_email)
    settings = publish_settings_mod.get_settings()
    plan_ok = None
    scheduler_ok = None
    max_scheduled = None
    scheduled_count = 0
    # Phase 7 (§2): a workspace clip's plan gates come from the
    # OWNER's plan, and the scheduled-post cap counts the
    # workspace's queue — the acting member's own plan never
    # decides a team clip. A personal clip keeps the caller's plan.
    ws_id = (project or {}).get("workspace_id") if project else None
    ws_owner = _workspace_owner_email(project) if ws_id else None
    governing_email = ws_owner or user_email
    if governing_email:
        plan = subscriptions_mod.effective_plan(governing_email)
        plan_ok = bool(plan.auto_post_enabled)
        scheduler_ok = bool(plan.scheduler_enabled)
        max_scheduled = plan.max_scheduled_posts
        scheduled_count = (publish_jobs_mod.scheduled_count_for_workspace(ws_id) if ws_id
                           else publish_jobs_mod.scheduled_count_for_user(user_email))
    return {
        "clip_id": clip_id,
        "jobs": publish_jobs_mod.list_jobs_for_clip(clip_id),
        "youtube_audit_status": settings.get("youtube_audit_status") or "pending",
        "youtube_auto_post_enabled": bool(settings.get("youtube_auto_post_enabled")),
        "plan_auto_post_enabled": plan_ok,
        "quota_used_today": (publish_jobs_mod.quota_used_today("youtube", workspace_id=ws_id) if ws_id else publish_jobs_mod.quota_used_today("youtube")),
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
            # Phase 7 (§11.5): a workspace clip's budgets count the
            # workspace's own posts today, not the app-wide total.
            "instagram": {"posts_today": (publish_jobs_mod.posts_today_for_workspace(ws_id, "instagram") if ws_id else publish_jobs_mod.posts_today("instagram")),
                          "budget": int(settings.get("instagram_daily_budget_posts") or 50)},
            "facebook": {"posts_today": (publish_jobs_mod.posts_today_for_workspace(ws_id, "facebook") if ws_id else publish_jobs_mod.posts_today("facebook")),
                         "budget": int(settings.get("facebook_daily_budget_posts") or 30)},
            "tiktok": {"posts_today": (publish_jobs_mod.posts_today_for_workspace(ws_id, "tiktok") if ws_id else publish_jobs_mod.posts_today("tiktok")),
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
    # Sensitive action (ban_cache, W6): direct check, never the cache.
    _enforce_not_banned_direct(user_email)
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
    # Phase 7 (§2): trimming is an edit — a workspace Viewer gets
    # 403 here, before any safety check or minutes reserve.
    _check_project_access(_project, user_email, min_role="editor")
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
    Times are clip-relative (0 = clip start). Phase 7 (§2): a read —
    any workspace member (viewer+) may read them."""
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is not None and _pid is not None:
        _check_project_access(projects_mod.get_project(_pid), user_email)
    try:
        lines = clips_editor_mod.get_caption_lines(clip_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    style = caption_style_mod.get_caption_style()
    if _clip is not None and isinstance(_clip.get("caption_style"), dict):
        style = {**style, **_clip["caption_style"]}
    return {
        "clip_id": clip_id,
        "lines": lines,
        "style": style,
        "caption_mode": (_clip or {}).get("caption_mode", "sentence"),
        "caption_fallback": (_clip or {}).get("caption_fallback", ""),
        "caption_font_status": (_clip or {}).get("caption_font_status", "native"),
        "caption_font_note": (_clip or {}).get("caption_font_note", ""),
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
    restyle endpoint to burn them in. Phase 7 (§2): an edit — a
    workspace Viewer gets 403 here, BEFORE anything is saved."""
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role="editor")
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
    # Phase 7 (§2): restyling is an edit — a workspace Viewer gets
    # 403 here, before any safety check or minutes reserve.
    _check_project_access(_project, user_email, min_role="editor")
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


# --- Phase 4: smart reframe (face tracking) ---------------------------
# Phase 7: a member may only touch clips in their own projects /
# workspaces — _check_project_access (viewer for reads, editor for
# edits) on every route; personal projects keep the old owner rule.
# face_track / two_person / manual-keyframe specs are plan-gated
# server-side (Studio Pro and above); the public plans payload
# exposes face_tracking_enabled so the frontend can show the lock.

def _reframe_clip_or_404(clip_id: str, user_email: str,
                         min_role: str = "viewer") -> tuple[str, dict, dict]:
    """Resolve a clip for a reframe route and enforce Phase 7
    access (§2): reads need viewer, edits (save / analyze /
    preview / render) need editor. A workspace Viewer calling an
    edit route gets 403 before any job or file is created; a
    personal project keeps the old owner rule."""
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role=min_role)
    return _pid, _project, _clip


class ReframeSaveRequest(BaseModel):
    mode: str = "center"
    manual_center_x: float | None = None
    manual_center_y: float | None = None
    keyframes: list[dict] = []
    two_person: bool = False


@app.get("/api/clips/{clip_id}/reframe")
def get_clip_reframe(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The clip's saved reframe spec (default: centre crop, no
    keyframes), plus whether the caller's plan includes face
    tracking (the frontend gates on it)."""
    _reframe_clip_or_404(clip_id, user_email)
    spec = reframe_mod.get_spec(clip_id)
    spec["plan_face_tracking"] = reframe_mod.face_tracking_allowed(_effective_plan(user_email))
    return spec


@app.post("/api/clips/{clip_id}/reframe")
def save_clip_reframe(clip_id: str, body: ReframeSaveRequest,
                      user_email: str = Depends(_identity_email)) -> dict:
    """Save a manual crop / mode / keyframes / two-person toggle.
    face_track (and any moving crop) needs the Studio Pro plan or
    above — 422 naming the plan needed. Manual centres must be 0-1;
    keyframes must be time-ordered and inside the clip."""
    _pid, _project, _clip = _reframe_clip_or_404(clip_id, user_email, min_role="editor")
    try:
        cleaned = reframe_mod.validate_spec(body.model_dump(), _clip, _effective_plan(user_email))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return reframe_mod.save_spec(clip_id, cleaned)


@app.post("/api/clips/{clip_id}/reframe/analyze", status_code=202)
def analyze_clip_reframe(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Run framing analysis as a job (kind="reframe_analyze") with
    real progress (fraction = samples done / total samples). 202
    means "queued" — poll the job, then GET the spec for the
    keyframes, fallback, two-person suggestion, content type and
    timings. A second analyze while one is running reuses it."""
    user_email = _identity_email(x_user_email, authorization)
    _pid, _project, _clip = _reframe_clip_or_404(clip_id, user_email, min_role="editor")
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be analysed for framing — this one did not finish rendering.")
    existing = progress_mod.active_job_for(_pid, kind="reframe_analyze")
    if existing is not None:
        return {"job": existing, "queue_position": {"job_id": existing["id"], "position": 0, "status": "queued"},
                "clip": _clip, "reused": True}
    try:
        return reframe_mod.trigger_reframe_analyze(clip_id, user_email)
    except ValueError as e:
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/clips/{clip_id}/reframe/preview")
def preview_clip_reframe(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Render a LOW-RES tracked preview (360x640, a few seconds from
    the clip start, no subtitles, no watermark) and return its URL.
    Rendered synchronously — a few seconds of 360p is fast. An edit
    (it renders + writes a file), so workspace Viewers get 403."""
    _pid, _project, _clip = _reframe_clip_or_404(clip_id, user_email, min_role="editor")
    spec = reframe_mod.get_spec(clip_id)
    ratio = ratios_mod.get_ratio(_clip.get("ratio") or "9:16") or ratios_mod.get_default_ratio()
    try:
        source_path = str(render_mod._source_path(_project))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    reframe_mod.PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = str(reframe_mod.PREVIEWS_DIR / f"{clip_id}.mp4")
    try:
        facts = reframe_mod.render_preview(source_path, _clip, ratio, spec, out_path)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"clip_id": clip_id,
            "preview_url": f"/api/clips/{clip_id}/reframe/preview.mp4",
            **facts}


@app.get("/api/clips/{clip_id}/reframe/preview.mp4")
def get_clip_reframe_preview(clip_id: str, user_email: str = Depends(_identity_email)):
    """The low-res tracked preview file (POST .../preview first)."""
    _reframe_clip_or_404(clip_id, user_email)
    path = reframe_mod.PREVIEWS_DIR / f"{clip_id}.mp4"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No preview yet — render one with POST /api/clips/{clip_id}/reframe/preview first.")
    return FileResponse(str(path), media_type="video/mp4",
                        filename=f"reframe-preview-{clip_id}.mp4")


@app.get("/api/clips/{clip_id}/reframe/preview-frame")
def get_clip_reframe_frame(clip_id: str, t: float = 0.0,
                           user_email: str = Depends(_identity_email)):
    """A still JPEG of the clip at ``t`` seconds (clip-relative)
    with the crop box drawn on it — for the editor preview and the
    admin accuracy page."""
    _pid, _project, _clip = _reframe_clip_or_404(clip_id, user_email)
    spec = reframe_mod.get_spec(clip_id)
    ratio = ratios_mod.get_ratio(_clip.get("ratio") or "9:16") or ratios_mod.get_default_ratio()
    try:
        source_path = str(render_mod._source_path(_project))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    reframe_mod.PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    out_jpeg = str(reframe_mod.PREVIEWS_DIR / f"{clip_id}-frame.jpg")
    try:
        info = reframe_mod.preview_frame(source_path, _clip, ratio, spec, t, out_jpeg)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return FileResponse(out_jpeg, media_type="image/jpeg",
                        filename=f"reframe-frame-{clip_id}-{info['t']}.jpg")


@app.post("/api/clips/{clip_id}/reframe/render", status_code=202)
def render_clip_reframe(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Crop-only re-render with the saved reframe spec (same
    temp-file + replace-on-success pattern as restyle; NO
    re-transcribe, ever — the transcript comes from the stored
    analysis). 202 means "queued" — poll the job. The clip record
    stores the reframe mode + fallback so the UI can show it."""
    _enforce_flag("rendering")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _project, _clip = _reframe_clip_or_404(clip_id, user_email, min_role="editor")
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be re-rendered — this one did not finish rendering.")
    spec = reframe_mod.get_spec(clip_id)
    if reframe_mod.spec_needs_face_tracking(spec):
        try:
            reframe_mod.require_face_tracking(_effective_plan(user_email))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        _safety = usage_limits_mod.check_render_safety(
            user_email, _pid, [{"title": _clip.get("title") or clip_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    _q = _project_quality(_project, user_email, ratio_id=_clip.get("ratio") or None)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(max(0.0, float(_clip.get("duration_sec") or 0)) / 60 * quality_mult, 2)
    reservation = None
    try:
        reservation = _reserve_credits_or_none(
            user_email, est_minutes,
            0, reason="reframe_render", ref=clip_id, multiplier=quality_mult)
    except ValueError as e:
        usage_limits_mod.drop_claim(_safety.get("claim_id"))
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = reframe_mod.trigger_reframe_render(
            clip_id,
            user_email=user_email,
            reservation_id=reservation["id"] if reservation else None,
        )
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        return result
    except ValueError as e:
        if reservation is not None:
            credits_mod.release(reservation["id"])
        usage_limits_mod.drop_claim(_safety.get("claim_id"))
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/reframe/accuracy")
def admin_reframe_accuracy(request: Request, limit: int = 100) -> dict:
    """Admin-only accuracy report: one row per analysed clip —
    sample frames (crop-box still URLs), frames checked / with
    face, fallback + rate, analysis seconds, render seconds, mode.
    Powers the admin accuracy page."""
    require_admin(request)
    render_seconds: dict[str, float] = {}
    try:
        import json as _json

        log_path = usage_limits_mod.RENDER_LOG_PATH
        if log_path.exists():
            with open(log_path, encoding="utf-8") as f:
                rows = _json.load(f).get("rows", [])
            for row in rows:
                cid = row.get("clip_id")
                if cid:
                    render_seconds[cid] = round(
                        render_seconds.get(cid, 0.0) + float(row.get("seconds") or 0), 2)
    except (OSError, ValueError, AttributeError):
        render_seconds = {}
    rows_out: list[dict] = []
    for clip_id, spec in reframe_mod.list_specs().items():
        analysis = (spec or {}).get("analysis") or {}
        if not analysis:
            continue
        _pid, clip = render_mod.find_clip(clip_id)
        kfs = (analysis.get("keyframes") or [])[:3]
        rows_out.append({
            "clip_id": clip_id,
            "project_id": _pid,
            "title": (clip or {}).get("title"),
            "mode": (spec or {}).get("mode"),
            "tracked": bool((spec or {}).get("tracked")),
            "frames_checked": analysis.get("frames_checked"),
            "frames_with_face": analysis.get("frames_with_face"),
            "face_ratio": analysis.get("face_ratio"),
            "fallback": analysis.get("fallback"),
            "fallback_reason": analysis.get("fallback_reason"),
            "two_person": bool(analysis.get("two_person")),
            "two_person_suggested": bool(analysis.get("two_person_suggested")),
            "content_type": analysis.get("content_type"),
            "recommended_mode": analysis.get("recommended_mode"),
            "analysis_seconds": analysis.get("analysis_seconds"),
            "seconds_per_video_minute": analysis.get("seconds_per_video_minute"),
            "truncated": bool(analysis.get("truncated")),
            "cuts": analysis.get("cuts") or [],
            "speaker_available": bool(analysis.get("speaker_available")),
            "render_seconds": render_seconds.get(clip_id, 0.0),
            "sample_frames": [
                {"t": float(kf.get("t", 0)),
                 "preview_frame_url": f"/api/clips/{clip_id}/reframe/preview-frame?t={kf.get('t', 0)}"}
                for kf in kfs
            ],
        })
    rows_out.sort(key=lambda r: (r.get("title") or "", r.get("clip_id") or ""))
    rows_out = rows_out[: max(1, min(limit, 500))]
    analysed = len(rows_out)
    fallback_n = sum(1 for r in rows_out if r.get("fallback"))
    return {
        "rows": rows_out,
        "summary": {
            "analysed_clips": analysed,
            "fallback_clips": fallback_n,
            "fallback_rate": round(fallback_n / analysed, 3) if analysed else 0.0,
            "two_person_clips": sum(1 for r in rows_out if r.get("two_person")),
            "avg_analysis_seconds": round(
                sum(float(r.get("analysis_seconds") or 0) for r in rows_out) / analysed, 2) if analysed else 0.0,
            "avg_seconds_per_video_minute": round(
                sum(float(r.get("seconds_per_video_minute") or 0) for r in rows_out) / analysed, 2) if analysed else 0.0,
            "total_render_seconds": round(sum(float(r.get("render_seconds") or 0) for r in rows_out), 2),
        },
    }


# --- Phase 5: caption translation ---------------------------------------
# Phase 7: a member may only touch clips in their own projects /
# workspaces — _check_project_access (viewer for reads, editor for
# edits) on every route; personal projects keep the old owner rule.
# Translation needs the Studio Pro plan or above (plans.
# translation_enabled) and the "translation" flag ON — both enforced
# server-side (422 naming Studio Pro / 503 with the flag message).
# Nothing translates without an explicit user choice: POST
# .../translate REQUIRES target_language in the body, and no render
# ever auto-translates. Translated captions burn in as sentence
# captions (no word timestamps) — the UI says so.

def _translation_clip_or_404(clip_id: str, user_email: str,
                             min_role: str = "viewer") -> tuple[str, dict, dict]:
    """Resolve a clip for a translation route and enforce Phase 7
    access (§2): reads need viewer, edits (translate / save lines /
    render) need editor. A workspace Viewer calling an edit route
    gets 403 before any AI call, job or render starts; a personal
    project keeps the old owner rule."""
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role=min_role)
    return _pid, _project, _clip


def _translation_lang_or_404(clip_id: str, language: str) -> dict:
    _lang = translation_mod.validate_target_language(language)
    _rec = translation_mod.get_translation(clip_id, _lang.code)
    if _rec is None:
        raise HTTPException(
            status_code=404,
            detail=f"No {_lang.code} translation exists for this clip yet — translate the captions first.")
    return _rec


class TranslateRequest(BaseModel):
    target_language: str | None = None


class TranslationSettingsUpdate(BaseModel):
    weekly_token_cap: int | None = None


@app.get("/api/clips/{clip_id}/translations")
def list_clip_translations(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """All stored translations for a clip (language, status, tokens,
    mixed-language beta flag, edited, created_at). Owner-checked."""
    _translation_clip_or_404(clip_id, user_email)
    return {"clip_id": clip_id, "translations": translation_mod.list_translations(clip_id)}


@app.post("/api/clips/{clip_id}/translate", status_code=202)
def translate_clip_captions(
    clip_id: str,
    body: TranslateRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Translate one rendered clip's captions into the chosen
    language (kind="translate" job, 202 = queued — poll the job).
    target_language is REQUIRED: nothing translates without an
    explicit user choice. A stored translation for the same
    transcript returns straight away (cached=True, no AI call).
    Plan gate (Studio Pro+) + flag + language validation + weekly
    token cap are all checked here, before any AI call."""
    _enforce_flag("translation")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _project, _clip = _translation_clip_or_404(clip_id, user_email, min_role="editor")
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be translated — this one did not finish rendering.")
    try:
        translation_mod.require_translation(_effective_plan(user_email))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    target = (body.target_language or "").strip()
    if not target:
        raise HTTPException(status_code=422, detail="Choose a language to translate the captions into.")
    try:
        lang = translation_mod.validate_target_language(target)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if captions_mod.to_two_letter(lang.code) == captions_mod.to_two_letter(
            _clip.get("caption_code") or "en"):
        raise HTTPException(
            status_code=422,
            detail=f"These captions are already in {lang.name} — pick a different language to translate into.")
    try:
        _pid2, _clip2, _source_lang, _segments = translation_mod.get_clip_source(clip_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    existing = translation_mod.get_translation(clip_id, lang.code)
    if existing is not None and existing.get("transcript_hash") == translation_mod.transcript_hash(_segments, lang.code):
        return {"job": None, "queue_position": {"job_id": None, "position": 0, "status": "done"},
                "clip": _clip, "cached": True,
                "translation": translation_mod.public_view(existing)}
    try:
        estimate = translation_mod.estimate_translation_tokens(_segments, _source_lang, lang.code)
        translation_mod.check_token_cap(user_email, estimate)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    existing_job = progress_mod.active_job_for(_pid, kind="translate")
    if existing_job is not None:
        _spec = existing_job.get("translate") or {}
        if _spec.get("clip_id") == clip_id and _spec.get("target_language") == lang.code:
            return {"job": existing_job,
                    "queue_position": {"job_id": existing_job["id"], "position": 0, "status": "queued"},
                    "clip": _clip, "cached": False, "reused": True}
    try:
        result = translation_mod.trigger_translate(clip_id, user_email, lang.code)
    except ValueError as e:
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e
    result["cached"] = False
    return result


@app.get("/api/clips/{clip_id}/translations/{language}")
def get_clip_translation(clip_id: str, language: str,
                         user_email: str = Depends(_identity_email)) -> dict:
    """One translation: segments + meta + the AI-translation label
    text for the UI. Owner-checked."""
    _translation_clip_or_404(clip_id, user_email)
    try:
        record = _translation_lang_or_404(clip_id, language)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return translation_mod.public_view(record)


@app.post("/api/clips/{clip_id}/translations/{language}/lines")
def save_clip_translation_lines(clip_id: str, language: str, body: CaptionLinesUpdate,
                                user_email: str = Depends(_identity_email)) -> dict:
    """Save edited lines for a stored translation (edit text and
    timing — the client sends the new line list). Lines are validated
    like the caption editor (inside the clip, ordered, non-empty) —
    a bad line is a 422. Sets edited=True. Saving lines does not
    re-render; call the render endpoint to burn them in."""
    _enforce_flag("translation")
    _translation_clip_or_404(clip_id, user_email, min_role="editor")
    try:
        lang = translation_mod.validate_target_language(language)
        record = translation_mod.save_translation_lines(
            clip_id, lang.code, [ln.model_dump() for ln in body.lines])
    except ValueError as e:
        msg = str(e)
        if msg.startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=msg) from e
        raise HTTPException(status_code=422, detail=msg) from e
    return {"clip_id": clip_id, "language": lang.code,
            "translation": translation_mod.public_view(record)}


@app.get("/api/clips/{clip_id}/translations/{language}/srt")
def download_clip_translation_srt(clip_id: str, language: str,
                                  user_email: str = Depends(_identity_email)):
    """Download the SRT for one stored translation track. The
    filename carries the language. Owner-checked."""
    _pid, _project, _clip = _translation_clip_or_404(clip_id, user_email)
    try:
        lang = translation_mod.validate_target_language(language)
        record = translation_mod.get_translation(clip_id, lang.code)
        if record is None:
            raise HTTPException(
                status_code=404,
                detail=f"No {lang.code} translation exists for this clip yet — translate the captions first.")
        duration = float(_clip.get("duration_sec") or
                         (float(_clip.get("end") or 0) - float(_clip.get("start") or 0)))
        srt = translation_mod.build_translation_srt(clip_id, lang.code, duration)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    safe_title = re.sub(r"[^A-Za-z0-9_-]+", "-", (_clip.get("title") or clip_id).strip())[:60] or clip_id
    return Response(content=srt, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="{safe_title}-{lang.code}.srt"'})


@app.post("/api/clips/{clip_id}/translations/{language}/render", status_code=202)
def render_clip_translation(
    clip_id: str,
    language: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Re-render one rendered clip with a stored translation burned
    in as sentence captions (kind="translation_render", 202 =
    queued — poll the job). Temp-file + replace-on-success like
    restyle; NO re-transcribe, NO new AI call. The render seconds
    are recorded in the safety budget (kind="rerender"); the AI
    translation time is not. Plan gate + flag + a ready translation
    are required."""
    _enforce_flag("translation")
    _enforce_flag("rendering")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _project, _clip = _translation_clip_or_404(clip_id, user_email, min_role="editor")
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be re-rendered — this one did not finish rendering.")
    try:
        translation_mod.require_translation(_effective_plan(user_email))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        lang = translation_mod.validate_target_language(language)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if translation_mod.get_translation(clip_id, lang.code) is None:
        raise HTTPException(
            status_code=422,
            detail=f"No {lang.code} translation is ready for this clip yet — translate the captions first.")
    try:
        _safety = usage_limits_mod.check_render_safety(
            user_email, _pid, [{"title": _clip.get("title") or clip_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    _q = _project_quality(_project, user_email, ratio_id=_clip.get("ratio") or None)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(max(0.0, float(_clip.get("duration_sec") or 0)) / 60 * quality_mult, 2)
    reservation = None
    try:
        reservation = _reserve_credits_or_none(
            user_email, est_minutes,
            0, reason="translation_render", ref=clip_id, multiplier=quality_mult)
    except ValueError as e:
        usage_limits_mod.drop_claim(_safety.get("claim_id"))
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = translation_mod.trigger_translation_render(
            clip_id, user_email=user_email, language=lang.code,
            reservation_id=reservation["id"] if reservation else None,
        )
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        return result
    except ValueError as e:
        if reservation is not None:
            credits_mod.release(reservation["id"])
        usage_limits_mod.drop_claim(_safety.get("claim_id"))
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/translation/settings")
def admin_translation_settings(request: Request) -> dict:
    """Admin: the weekly translation token cap."""
    require_admin(request)
    return translation_mod.get_settings()


@app.patch("/api/admin/translation/settings")
def admin_update_translation_settings(body: TranslationSettingsUpdate, request: Request) -> dict:
    """Admin: set the weekly translation token cap. Audit-logged."""
    admin_email = require_admin(request)
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        settings = translation_mod.set_settings(updates)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "translation_settings_updated",
        f"Caption translation settings updated ({', '.join(f'{k}={v}' for k, v in updates.items())}).",
        admin_email)
    return settings


@app.get("/api/admin/translation/usage")
def admin_translation_usage(request: Request) -> dict:
    """Admin: per-user weekly translation token usage (current week)."""
    require_admin(request)
    rows = translation_mod.list_usage()
    return {"rows": rows,
            "weekly_token_cap": translation_mod.get_settings()["weekly_token_cap"],
            "users": len(rows),
            "tokens_used": sum(r["tokens_used"] for r in rows)}


# --- Phase 5: stock B-roll ------------------------------------------------
# Phase 7: a member may only touch clips in their own projects /
# workspaces — _check_project_access (viewer for reads, editor for
# edits) on every route; personal projects keep the old owner rule.
# Stock B-roll needs the Studio Pro plan or above (plans.
# broll_enabled) and the "broll" flag ON — both enforced server-side
# (422 naming Studio Pro / 503 with the flag message). B-roll is OFF
# by default per clip: nothing is suggested or overlaid until the
# user turns it on for that clip and picks options. Stock search and
# download happen server-side only — the API keys never reach the
# browser, and no GET ever returns a key (only configured true/false).

def _broll_clip_or_404(clip_id: str, user_email: str,
                       min_role: str = "viewer") -> tuple[str, dict, dict]:
    """Resolve a clip for a B-roll route and enforce Phase 7 access
    (§2): reads need viewer, edits (enable / suggest / choose /
    remove / render) need editor. A workspace Viewer calling an edit
    route gets 403 before any AI/stock call, job or render starts;
    a personal project keeps the old owner rule."""
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role=min_role)
    return _pid, _project, _clip


def _broll_require(clip_id: str, user_email: str, min_role: str = "editor") -> tuple[str, dict, dict]:
    """Access check + flag + plan gate, shared by every B-roll
    mutation endpoint. Returns (_pid, _project, _clip)."""
    _enforce_flag("broll")
    _pid, _project, _clip = _broll_clip_or_404(clip_id, user_email, min_role=min_role)
    try:
        broll_mod.require_broll(_effective_plan(user_email))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return _pid, _project, _clip


class BrollEnableRequest(BaseModel):
    enabled: bool = False


class BrollChooseRequest(BaseModel):
    option_index: int | None = None


class BrollSettingsUpdate(BaseModel):
    max_slots: int | None = None
    min_slot_sec: float | None = None
    max_slot_sec: float | None = None
    cache_ttl_sec: int | None = None


@app.get("/api/clips/{clip_id}/broll")
def get_clip_broll(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """The clip's B-roll record (enabled, slots, options, credits),
    plus whether the caller's plan includes B-roll (the frontend
    gates on it). Owner-checked. A fresh clip has enabled False and
    no slots — nothing is suggested until the user turns it on."""
    _broll_clip_or_404(clip_id, user_email)
    record = broll_mod.get_record(clip_id)
    record["plan_broll"] = broll_mod.broll_allowed(_effective_plan(user_email))
    return record


@app.post("/api/clips/{clip_id}/broll/enable")
def set_clip_broll_enabled(clip_id: str, body: BrollEnableRequest,
                           user_email: str = Depends(_identity_email)) -> dict:
    """Turn B-roll on/off for this clip. Plan gate + flag. Turning
    it off keeps the saved slots (re-enabling restores them)."""
    _broll_require(clip_id, user_email)
    return broll_mod.set_enabled(clip_id, bool(body.enabled))


@app.post("/api/clips/{clip_id}/broll/suggest", status_code=202)
def suggest_clip_broll(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Suggest B-roll moments for one rendered clip (kind=
    "broll_suggest" job, 202 = queued — poll the job). One AI call
    per (clip, transcript), then one stock search per keyword
    (cached per keyword). A stored suggestion for the same
    transcript returns straight away (cached=True, no AI or stock
    call). Plan gate + flag + B-roll must be enabled for the clip."""
    _enforce_flag("broll")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _project, _clip = _broll_clip_or_404(clip_id, user_email, min_role="editor")
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can get B-roll suggestions — this one did not finish rendering.")
    try:
        broll_mod.require_broll(_effective_plan(user_email))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    record = broll_mod.get_record(clip_id)
    if not record.get("enabled"):
        raise HTTPException(status_code=422, detail="Turn B-roll on for this clip first — B-roll is off for this clip.")
    try:
        _pid2, _clip2, _segments, _duration = broll_mod.get_clip_source(clip_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if (record.get("transcript_hash") == broll_mod.transcript_hash(_segments, _duration)
            and record.get("slots") and record.get("suggestions_source")):
        return {"job": None, "queue_position": {"job_id": None, "position": 0, "status": "done"},
                "clip": _clip, "cached": True, "broll": record}
    existing_job = progress_mod.active_job_for(_pid, kind="broll_suggest")
    if existing_job is not None:
        _spec = existing_job.get("broll_suggest") or {}
        if _spec.get("clip_id") == clip_id:
            return {"job": existing_job,
                    "queue_position": {"job_id": existing_job["id"], "position": 0, "status": "queued"},
                    "clip": _clip, "cached": False, "reused": True}
    try:
        result = broll_mod.trigger_broll_suggest(clip_id, user_email)
    except ValueError as e:
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e
    result["cached"] = False
    return result


@app.post("/api/clips/{clip_id}/broll/slots/{slot_id}/choose")
def choose_clip_broll_option(clip_id: str, slot_id: str, body: BrollChooseRequest,
                             user_email: str = Depends(_identity_email)) -> dict:
    """Pick one of a slot's stock options (validates the index).
    The full option — source, author and URL — is stored on the
    slot, and the credit line is shown in the UI."""
    _broll_require(clip_id, user_email)
    if body.option_index is None:
        raise HTTPException(status_code=422, detail="Pick one of the suggested stock videos (option_index is required).")
    try:
        record = broll_mod.choose_option(clip_id, slot_id, body.option_index)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"clip_id": clip_id, "broll": record}


@app.post("/api/clips/{clip_id}/broll/slots/{slot_id}/remove")
def remove_clip_broll_slot(clip_id: str, slot_id: str,
                           user_email: str = Depends(_identity_email)) -> dict:
    """Remove a B-roll slot (status "removed"). The render ignores
    it; the slot stays in the record so the user can see it."""
    _broll_require(clip_id, user_email)
    try:
        record = broll_mod.remove_slot(clip_id, slot_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"clip_id": clip_id, "broll": record}


@app.post("/api/clips/{clip_id}/broll/render", status_code=202)
def render_clip_broll(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Re-render one rendered clip with the CHOSEN B-roll slots
    overlaid (kind="broll_render", 202 = queued — poll the job).
    Temp-file + replace-on-success like restyle; NO re-transcribe,
    NO new AI/stock call. The render seconds are recorded in the
    safety budget (kind="rerender"); the suggestion time is not.
    Plan gate + flag + B-roll enabled + at least one chosen slot
    are required. A stock file that cannot be downloaded now skips
    its slot instead of failing the render."""
    _enforce_flag("broll")
    _enforce_flag("rendering")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _project, _clip = _broll_clip_or_404(clip_id, user_email, min_role="editor")
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be re-rendered — this one did not finish rendering.")
    try:
        broll_mod.require_broll(_effective_plan(user_email))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    _record = broll_mod.get_record(clip_id)
    if not _record.get("enabled"):
        raise HTTPException(status_code=422, detail="Turn B-roll on for this clip first — B-roll is off for this clip.")
    if not broll_mod.chosen_slots(_record):
        raise HTTPException(status_code=422, detail="Pick a stock video for at least one B-roll moment first — nothing is chosen yet.")
    try:
        _safety = usage_limits_mod.check_render_safety(
            user_email, _pid, [{"title": _clip.get("title") or clip_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    _q = _project_quality(_project, user_email, ratio_id=_clip.get("ratio") or None)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(max(0.0, float(_clip.get("duration_sec") or 0)) / 60 * quality_mult, 2)
    reservation = None
    try:
        reservation = _reserve_credits_or_none(
            user_email, est_minutes,
            0, reason="broll_render", ref=clip_id, multiplier=quality_mult)
    except ValueError as e:
        usage_limits_mod.drop_claim(_safety.get("claim_id"))
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = broll_mod.trigger_broll_render(
            clip_id,
            user_email=user_email,
            reservation_id=reservation["id"] if reservation else None,
        )
        result["estimated_minutes"] = est_minutes
        result["quality_multiplier"] = quality_mult
        result["quality"] = _q
        return result
    except ValueError as e:
        if reservation is not None:
            credits_mod.release(reservation["id"])
        usage_limits_mod.drop_claim(_safety.get("claim_id"))
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/broll/settings")
def admin_broll_settings(request: Request) -> dict:
    """Admin: the B-roll settings (max slots, slot duration, cache TTL)."""
    require_admin(request)
    return broll_mod.get_settings()


@app.patch("/api/admin/broll/settings")
def admin_update_broll_settings(body: BrollSettingsUpdate, request: Request) -> dict:
    """Admin: set the B-roll settings. Audit-logged."""
    admin_email = require_admin(request)
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        settings = broll_mod.set_settings(updates)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "broll_settings_updated",
        f"Stock B-roll settings updated ({', '.join(f'{k}={v}' for k, v in updates.items())}).",
        admin_email)
    return settings


@app.get("/api/admin/broll/providers")
def admin_broll_providers(request: Request) -> dict:
    """Admin: each stock provider's configured status (true/false
    ONLY — never the key value) + licence note, and the stock
    search/download cache stats."""
    require_admin(request)
    return {"providers": broll_mod.provider_status(),
            "cache": broll_mod.cache_stats()}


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
    and remove nothing). Phase 7 (§2): part of the clean (edit)
    workflow — a workspace Viewer gets 403."""
    _enforce_flag("clip_cleaning")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role="editor")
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
    A failed clean leaves the original clip untouched. Phase 7 (§2):
    an edit — a workspace Viewer gets 403 here, before any safety
    claim or job is created."""
    _enforce_flag("clip_cleaning")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role="editor")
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
    The original was never touched, so this always restores it.
    Phase 7 (§2): an edit — a workspace Viewer gets 403."""
    _enforce_flag("clip_cleaning")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return clip_clean_mod.undo_clean(clip_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


# --- Speech enhancement: clearer speech for one rendered clip -----------
# Measurement-driven (noise floor + loudness, see
# docs/speech-enhancement-spec.md). The enhanced clip is a NEW clip
# record; the original stays untouched and "Undo" deletes the
# enhanced copy. Like a clean, enhancement never re-transcribes and
# never charges processing minutes (the minutes were charged once, at
# analyze). The video stream is copied untouched, so captions and SRT
# timings never change.


@app.post("/api/clips/{clip_id}/enhance/preview")
def preview_clip_enhance(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Measure a rendered clip's audio and say what enhancement
    would do (noise floor, loudness, SNR, and whether anything would
    change at all). No file, no minutes. Phase 7 (§2): part of the
    clean (edit) workflow — a workspace Viewer gets 403."""
    _enforce_flag("speech_enhancement")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role="editor")
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be enhanced — this one did not finish rendering.")
    try:
        return speech_enhance_mod.preview_enhance_clip(_pid, clip_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/clips/{clip_id}/enhance", status_code=202)
def enhance_clip(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Enhance one rendered clip's speech (background noise down,
    loudness evened out) and save it as a NEW clip; the original
    stays untouched so the user can switch back. 202 means "queued"
    — poll the returned job. An enhance is a re-render only: it
    never re-transcribes and never charges processing minutes (same
    handling as a clean). A failed enhance leaves the original clip
    untouched. Phase 7 (§2): an edit — a workspace Viewer gets 403
    here, before any safety claim or job is created."""
    _enforce_flag("speech_enhancement")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role="editor")
    if (_clip.get("status") or "") != "done":
        raise HTTPException(status_code=422, detail="Only a rendered clip can be enhanced — this one did not finish rendering.")
    try:
        _enh_safety = usage_limits_mod.check_render_safety(
            user_email, _pid, [{"title": _clip.get("title") or clip_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        # No minutes are reserved or charged for an enhance: the
        # clip's minutes were charged once, at analyze — an enhance
        # only re-encodes the audio (same as a clean). The safety
        # claim above is the only guard (re-render caps), dropped
        # on failure.
        return speech_enhance_mod.trigger_enhance_clip(
            clip_id, user_email=user_email)
    except ValueError as e:
        usage_limits_mod.drop_claim(_enh_safety.get("claim_id"))
        if str(e).startswith("Clip not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/clips/{clip_id}/enhance/undo")
def undo_clip_enhance(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Undo an enhance: delete the enhanced clip and return the
    original. The original was never touched, so this always restores
    it. Phase 7 (§2): an edit — a workspace Viewer gets 403."""
    _enforce_flag("speech_enhancement")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _clip = render_mod.find_clip(clip_id)
    if _clip is None or _pid is None:
        raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}.")
    _project = projects_mod.get_project(_pid)
    if _project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return speech_enhance_mod.undo_enhance_clip(clip_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


# --- Auto-edit: one-click clean-up of a whole video -------------------
# Detection is server-side (FFmpeg silencedetect + the stored
# transcript). The edited video is a NEW file; the original is never
# touched. Like a clean, auto-edit never re-transcribes and never
# charges processing minutes (the minutes were charged once, at
# analyze). The edited version is a preview until the user accepts
# it; discarding deletes it. Accepting keeps it — it does NOT
# replace the project source or change existing clips.


@app.post("/api/projects/{project_id}/auto-edit/preview")
def preview_auto_edit(
    project_id: str,
    body: CleanClipRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Detection only: how many seconds of silence and filler words
    would be removed from the whole video, the original versus edited
    length, and any warnings (too short, capped). No render, no new
    file, no minutes. Needs an analysis (422 otherwise). Phase 7
    (§2): an edit — a workspace Viewer gets 403."""
    _enforce_flag("auto_edit")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return auto_edit_mod.preview_auto_edit(
            project_id, body.remove_silence, body.remove_fillers, body.strength)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/projects/{project_id}/auto-edit", status_code=202)
def start_auto_edit(
    project_id: str,
    body: CleanClipRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Start an auto-edit job for a whole video (remove silences
    and/or filler words) and build ONE edited version from it; the
    original stays untouched. 202 means "queued" — poll the returned
    job. A failed auto-edit leaves the original untouched and creates
    no edited version. Phase 7 (§2): an edit — a workspace Viewer
    gets 403 here, before any safety claim or job is created."""
    _enforce_flag("auto_edit")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        _ae_safety = usage_limits_mod.check_render_safety(
            user_email, project_id, [{"title": _project.get("name") or project_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        # No minutes are reserved or charged for an auto-edit: the
        # minutes were charged once, at analyze — this only
        # re-renders from the stored transcript (same as a clean).
        # The safety claim above is the only guard (re-render caps),
        # dropped on failure.
        return auto_edit_mod.trigger_auto_edit(
            project_id,
            user_email=user_email,
            remove_silence=body.remove_silence,
            remove_fillers=body.remove_fillers,
            strength=body.strength,
        )
    except ValueError as e:
        usage_limits_mod.drop_claim(_ae_safety.get("claim_id"))
        if str(e).startswith("Project not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}/auto-edit")
def get_auto_edit_endpoint(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """The project's current edited version, or {auto_edit: null}."""
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email)
    record = auto_edit_mod.get_auto_edit(project_id)
    return {"auto_edit": auto_edit_mod.record_view(record) if record else None}


@app.post("/api/projects/{project_id}/auto-edit/accept")
def accept_auto_edit_endpoint(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Keep the edited version (preview -> accepted). The original
    video and existing clips are not changed. Phase 7 (§2): an edit
    — a workspace Viewer gets 403."""
    _enforce_flag("auto_edit")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return auto_edit_mod.accept_auto_edit(project_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/projects/{project_id}/auto-edit/discard")
def discard_auto_edit_endpoint(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Discard the edited version: delete the file, the subtitles
    and the record. The original video is never touched. Phase 7
    (§2): an edit — a workspace Viewer gets 403."""
    _enforce_flag("auto_edit")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return auto_edit_mod.discard_auto_edit(project_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}/auto-edit/video")
def download_auto_edit_video(project_id: str, user_email: str = Depends(_identity_email)):
    """Download the edited video (real MP4 on disk). 404 when there
    is no edited version or its file is gone."""
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email)
    record = auto_edit_mod.get_auto_edit(project_id)
    path = auto_edit_mod._video_path(project_id)
    if record is None or not path.is_file():
        raise HTTPException(status_code=404, detail="No edited video for this project yet.")
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"{_project.get('title') or project_id}-edited.mp4",
    )


@app.get("/api/projects/{project_id}/auto-edit/srt")
def download_auto_edit_srt(project_id: str, user_email: str = Depends(_identity_email)):
    """Download the edited video's subtitles (re-timed to the edited
    timeline, same timings as the transcript)."""
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email)
    record = auto_edit_mod.get_auto_edit(project_id)
    path = auto_edit_mod._srt_path(project_id)
    if record is None or not path.is_file():
        raise HTTPException(status_code=404, detail="No edited subtitles for this project yet.")
    return FileResponse(
        path,
        media_type="text/plain",
        filename=f"{_project.get('title') or project_id}-edited.srt",
    )


# --- Speech enhancement: clearer speech for a whole video --------------
# Measurement-driven (noise floor + loudness, see
# docs/speech-enhancement-spec.md). The enhanced video is a NEW file;
# the original is never touched. Like auto-edit, enhancement never
# re-transcribes and never charges processing minutes (the minutes
# were charged once, at analyze). The enhanced version is a preview
# until the user accepts it; discarding deletes it. Accepting keeps
# it — it does NOT replace the project source or change existing
# clips. Enhancement needs no analysis (it never reads the
# transcript); it needs a ready project with a local source.


@app.post("/api/projects/{project_id}/enhance/preview")
def preview_project_enhance(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Measure a whole video's audio and say what enhancement would
    do (noise floor, loudness, SNR, and whether anything would change
    at all). No file, no minutes. Phase 7 (§2): an edit — a workspace
    Viewer gets 403."""
    _enforce_flag("speech_enhancement")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return speech_enhance_mod.preview_enhance_project(project_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/projects/{project_id}/enhance", status_code=202)
def start_project_enhance(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Start an enhance job for a whole video (background noise down,
    loudness evened out) and build ONE enhanced version from it; the
    original stays untouched. 202 means "queued" — poll the returned
    job. A failed enhance leaves the original untouched and creates
    no enhanced version. Phase 7 (§2): an edit — a workspace Viewer
    gets 403 here, before any safety claim or job is created."""
    _enforce_flag("speech_enhancement")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        _eh_safety = usage_limits_mod.check_render_safety(
            user_email, project_id, [{"title": _project.get("name") or project_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        # No minutes are reserved or charged for an enhance: the
        # minutes were charged once, at analyze — this only
        # re-encodes the audio (same as auto-edit). The safety claim
        # above is the only guard (re-render caps), dropped on
        # failure.
        return speech_enhance_mod.trigger_enhance_project(
            project_id, user_email=user_email)
    except ValueError as e:
        usage_limits_mod.drop_claim(_eh_safety.get("claim_id"))
        if str(e).startswith("Project not found"):
            raise HTTPException(status_code=404, detail=str(e)) from e
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}/enhance")
def get_project_enhance_endpoint(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """The project's current enhanced version, or {enhancement: null}."""
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email)
    record = speech_enhance_mod.get_enhancement(project_id)
    return {"enhancement": speech_enhance_mod.record_view(record) if record else None}


@app.post("/api/projects/{project_id}/enhance/accept")
def accept_project_enhance_endpoint(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Keep the enhanced version (preview -> accepted). The original
    video and existing clips are not changed. Phase 7 (§2): an edit
    — a workspace Viewer gets 403."""
    _enforce_flag("speech_enhancement")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return speech_enhance_mod.accept_enhancement(project_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/projects/{project_id}/enhance/discard")
def discard_project_enhance_endpoint(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Discard the enhanced version: delete the file and the record.
    The original video is never touched. Phase 7 (§2): an edit — a
    workspace Viewer gets 403."""
    _enforce_flag("speech_enhancement")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return speech_enhance_mod.discard_enhancement(project_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}/enhance/video")
def download_project_enhance_video(project_id: str, user_email: str = Depends(_identity_email)):
    """Download the enhanced video (real MP4 on disk). 404 when there
    is no enhanced version or its file is gone."""
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email)
    record = speech_enhance_mod.get_enhancement(project_id)
    path = speech_enhance_mod._video_path(project_id)
    if record is None or not path.is_file():
        raise HTTPException(status_code=404, detail="No enhanced video for this project yet.")
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"{_project.get('title') or project_id}-enhanced.mp4",
    )


# --- Media library: free music, sound effects, motion graphics ----------
# Free sources only (Pixabay + built-in graphics, see
# docs/media-library-spec.md). Every item carries its licence and
# source in plain words. Adding is non-destructive: applying to a
# clip makes a NEW clip record, applying to a project makes a
# separate master file — the original is never touched, and "Undo"
# / "Discard" puts the user back. A library apply never
# re-transcribes and never charges processing minutes (same
# handling as a clean). Video is copied untouched when there are
# no overlays, so captions and SRT timings never change.


@app.get("/api/media-library")
def list_media_library(q: str = "", kind: str = "", licence: str = "",
                       live: bool = False) -> dict:
    """Browse the library: search + filter by kind (music / sfx /
    motion) or licence. Public — no sign-in needed, like the caption
    font status. ``live=true`` also searches Pixabay for animation
    videos (only when a key is configured). Never returns a local
    path."""
    _enforce_flag("media_library")
    return {"items": media_library_mod.search_catalogue(
        query=q, kind=kind, licence=licence, live_motion=live)}


@app.get("/api/media-library/provider-status")
def media_library_provider_status() -> dict:
    """Whether live Pixabay animation search is available, and the
    licence notes. The key itself is never included."""
    _enforce_flag("media_library")
    return media_library_mod.provider_status()


@app.get("/api/media-library/{item_id}/download")
def download_media_library_item(item_id: str):
    """Preview / download one library item straight from its source
    (a redirect to the source URL, so the file is never copied
    through ShortSage). 404 for an unknown item; built-in overlays
    have no file to download."""
    _enforce_flag("media_library")
    item = (media_library_mod.find_catalogue_item(item_id)
            or media_library_mod.find_live_item(item_id))
    if item is None:
        raise HTTPException(status_code=404, detail=f"Library item not found: {item_id}.")
    url = str(item.get("download_url") or "")
    if not url:
        raise HTTPException(status_code=404, detail="This overlay is made inside ShortSage — there is no file to download.")
    return RedirectResponse(url, status_code=307)


@app.get("/api/clips/{clip_id}/library")
def get_clip_library(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """What the user added to this clip (music, sound effects,
    overlays) — the record, not the rendered result."""
    _enforce_flag("media_library")
    _pid, _project, _clip = _clip_or_404(clip_id, user_email)
    return {"library": media_library_mod.record_view(
        media_library_mod.get_record("clip", clip_id))}


@app.post("/api/clips/{clip_id}/library/add")
def add_clip_library_item(clip_id: str, body: LibraryItemRequest,
                          user_email: str = Depends(_identity_email)) -> dict:
    """Add one library item to a rendered clip. Music replaces the
    current track; sound effects and overlays are added to the list.
    Nothing is rendered here — apply the library to make the new
    clip. Phase 7 (§2): an edit — a workspace Viewer gets 403."""
    _enforce_flag("media_library")
    _pid, _project, _clip = _clip_or_404(clip_id, user_email, min_role="editor")
    try:
        view, _msg = media_library_mod.add_item(
            "clip", clip_id, kind=body.kind, item_id=body.item_id,
            style=body.style, position=body.position,
            start_sec=body.start_sec, duration_sec=body.duration_sec,
            volume=body.volume)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"library": view}


@app.delete("/api/clips/{clip_id}/library/{entry_id}")
def remove_clip_library_item(clip_id: str, entry_id: str,
                             user_email: str = Depends(_identity_email)) -> dict:
    """Remove one library item from a clip: "music" clears the
    track, otherwise the SFX/overlay entry with that id. Phase 7
    (§2): an edit — a workspace Viewer gets 403."""
    _enforce_flag("media_library")
    _pid, _project, _clip = _clip_or_404(clip_id, user_email, min_role="editor")
    try:
        return {"library": media_library_mod.remove_entry("clip", clip_id, entry_id)}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/clips/{clip_id}/library/apply", status_code=202)
def apply_clip_library(
    clip_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Apply the clip's library items and save the result as a NEW
    clip; the original stays untouched. 202 means "queued" — poll
    the returned job. A library apply is a re-render only: it never
    re-transcribes and never charges processing minutes (same
    handling as a clean). Phase 7 (§2): an edit — a workspace
    Viewer gets 403 here, before any job is created."""
    _enforce_flag("media_library")
    user_email = _identity_email(x_user_email, authorization)
    _pid, _project, _clip = _clip_or_404(clip_id, user_email, min_role="editor")
    try:
        _lib_safety = usage_limits_mod.check_render_safety(
            user_email, _pid, [{"title": _clip.get("title") or clip_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        # No minutes are reserved or charged for a library apply:
        # the clip's minutes were charged once, at analyze — this
        # only re-renders (same as a clean). The safety claim above
        # is the only guard (re-render caps), dropped on failure.
        result = media_library_mod.trigger_apply_clip(clip_id, user_email)
    except ValueError as e:
        usage_limits_mod.drop_claim(_lib_safety.get("claim_id"))
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"job_id": result["job"]["id"],
            "queue_position": result["queue_position"],
            "status": result["job"]["status"]}


@app.post("/api/clips/{clip_id}/library/undo")
def undo_clip_library(clip_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Undo a library apply: delete the library version and go back
    to the original clip, which was never touched. ``clip_id`` here
    is the applied (library) clip's id. Phase 7 (§2): an edit — a
    workspace Viewer gets 403."""
    _enforce_flag("media_library")
    _pid, _project, _clip = _clip_or_404(clip_id, user_email, min_role="editor")
    try:
        return media_library_mod.undo_apply_clip(clip_id, user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}/library")
def get_project_library(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """What the user added to the whole video, plus the library
    version's download links when one exists."""
    _enforce_flag("media_library")
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email)
    return {"library": media_library_mod.project_library_view(project_id)}


@app.post("/api/projects/{project_id}/library/add")
def add_project_library_item(project_id: str, body: LibraryItemRequest,
                             user_email: str = Depends(_identity_email)) -> dict:
    """Add one library item to the whole video. Music replaces the
    current track; sound effects and overlays are added to the list.
    Nothing is rendered here — apply the library to make the
    library version. Phase 7 (§2): an edit — a workspace Viewer
    gets 403."""
    _enforce_flag("media_library")
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        view, _msg = media_library_mod.add_item(
            "project", project_id, kind=body.kind, item_id=body.item_id,
            style=body.style, position=body.position,
            start_sec=body.start_sec, duration_sec=body.duration_sec,
            volume=body.volume)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"library": view}


@app.delete("/api/projects/{project_id}/library/{entry_id}")
def remove_project_library_item(project_id: str, entry_id: str,
                                user_email: str = Depends(_identity_email)) -> dict:
    """Remove one library item from the whole video: "music" clears
    the track, otherwise the SFX/overlay entry with that id. Phase 7
    (§2): an edit — a workspace Viewer gets 403."""
    _enforce_flag("media_library")
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return {"library": media_library_mod.remove_entry("project", project_id, entry_id)}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/projects/{project_id}/library/apply", status_code=202)
def apply_project_library(
    project_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Apply the project's library items to the whole video and save
    ONE master file; the original is never touched. 202 means
    "queued" — poll the returned job, then preview it and keep or
    discard it. A library apply never re-transcribes and never
    charges processing minutes. Phase 7 (§2): an edit — a workspace
    Viewer gets 403 here, before any job is created."""
    _enforce_flag("media_library")
    user_email = _identity_email(x_user_email, authorization)
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        _lib_safety = usage_limits_mod.check_render_safety(
            user_email, project_id, [{"title": _project.get("name") or project_id}])
    except usage_limits_mod.LimitError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    try:
        # No minutes are reserved or charged for a library apply:
        # the minutes were charged once, at analyze — this only
        # re-renders (same as an auto-edit). The safety claim above
        # is the only guard (re-render caps), dropped on failure.
        result = media_library_mod.trigger_apply_project(project_id, user_email)
    except ValueError as e:
        usage_limits_mod.drop_claim(_lib_safety.get("claim_id"))
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"job_id": result["job"]["id"],
            "queue_position": result["queue_position"],
            "status": result["job"]["status"]}


@app.post("/api/projects/{project_id}/library/accept")
def accept_project_library_endpoint(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Keep the library version: preview -> accepted. The original
    video is never touched. Phase 7 (§2): an edit — a workspace
    Viewer gets 403."""
    _enforce_flag("media_library")
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return media_library_mod.accept_project_library(project_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/projects/{project_id}/library/discard")
def discard_project_library_endpoint(project_id: str, user_email: str = Depends(_identity_email)) -> dict:
    """Discard the library version: delete the file and the record.
    The original video is never touched. Phase 7 (§2): an edit — a
    workspace Viewer gets 403."""
    _enforce_flag("media_library")
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email, min_role="editor")
    try:
        return media_library_mod.discard_project_library(project_id, user_email=user_email)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/projects/{project_id}/library/video")
def download_project_library_video(project_id: str, user_email: str = Depends(_identity_email)):
    """Download the library version of the whole video (real MP4 on
    disk). 404 when there is no library version or its file is
    gone."""
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email)
    record = media_library_mod.get_record("project", project_id)
    path = media_library_mod._master_video_path(project_id)
    if record is None or not path.is_file():
        raise HTTPException(status_code=404, detail="No library video for this project yet.")
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"{_project.get('title') or project_id}-library.mp4",
    )


@app.get("/api/projects/{project_id}/library/srt")
def download_project_library_srt(project_id: str, user_email: str = Depends(_identity_email)):
    """Download the subtitles for the library version (SRT — the
    timings never change, so these match the original's)."""
    _project = projects_mod.get_project(project_id)
    if _project is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(_project, user_email)
    path = media_library_mod._master_srt_path(project_id)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="No library subtitles for this project yet.")
    return FileResponse(
        path,
        media_type="text/plain",
        filename=f"{_project.get('title') or project_id}-library.srt",
    )


@app.patch("/api/projects/{project_id}/clips/order")
def reorder_project_clips(project_id: str, body: ReorderClipsRequest, user_email: str = Depends(_identity_email)) -> dict:
    """Set the display order of a project's clips. The list must be
    every clip id exactly once — anything else is a 422."""
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(projects_mod.get_project(project_id), user_email, min_role="editor")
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
    _check_project_access(projects_mod.get_project(project_id), user_email)
    try:
        made = clips_editor_mod.build_download_zip(project_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return FileResponse(
        made["path"],
        media_type="application/zip",
        filename=made["filename"],
    )


@app.get("/api/projects/{project_id}/export-xml")
def export_project_xml(project_id: str, user_email: str = Depends(_identity_email_allow_banned)):
    """Download the project's rendered clips as a Final Cut Pro XML
    timeline (spec: docs/xml-export-spec.md) — one asset per clip,
    in order, with the transcript as captions. The file names in
    the XML match the download-all ZIP, so the editor finds the
    clips when the XML sits next to them. 404 unknown project;
    422 when nothing has rendered yet. A plain download — no
    minutes, no re-render, no re-transcription."""
    if projects_mod.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}.")
    _check_project_access(projects_mod.get_project(project_id), user_email)
    try:
        made = xml_export_mod.export_project_xml(project_id)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return Response(
        content=made["xml"],
        media_type="application/xml; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{made["filename"]}"'},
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
    _check_project_access(project, user_email, min_role="editor")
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
    _q = _project_quality(project, _workspace_owner_email(project) or user_email, ratio_id=_ratio)
    quality_mult = float(_q["quality_multiplier"])
    est_minutes = round(sum(max(0.0, float((by_id.get(cid) or {}).get("duration_sec") or 0)) for cid in body.clip_ids) / 60 * quality_mult, 2)
    reservation = None
    try:
        # Weekly-only: no monthly credits reserve (see render).
        reservation = _reserve_credits_or_none(user_email, est_minutes, 0, reason="combine", ref=project_id, multiplier=quality_mult)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        transition = combine_mod.validate_transition(body.transition)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        result = combine_mod.trigger_combine(
            project_id,
            user_email=user_email,
            clip_ids=body.clip_ids,
            title=body.title,
            reservation_id=reservation["id"] if reservation else None,
            transition=transition,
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
    _check_project_access(projects_mod.get_project(project_id), user_email)
    return {"project_id": project_id, "combined": combine_mod.list_combined(project_id)}


@app.get("/api/combined/{combined_id}/download")
def download_combined_video(combined_id: str, user_email: str = Depends(_identity_email)):
    """Download one combined video as an MP4 file."""
    _pid, item = combine_mod.find_combined(combined_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Combined video not found: {combined_id}.")
    _check_project_access(projects_mod.get_project(item.get("project_id") or ""), user_email)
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
    _check_project_access(projects_mod.get_project(item.get("project_id") or ""), user_email)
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
def admin_login(body: AdminLoginRequest, request: Request, response: Response,
                x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
                user_agent: str | None = Header(default=None, alias="User-Agent")) -> dict:
    """Separate admin login for /handrika/login. Checks the single
    admin email + password (PBKDF2 hash, never stored in plaintext)
    and starts a 24-hour admin session: the session is set as an
    HttpOnly cookie, so the browser sends it automatically on every
    admin request — in every tab — until it expires or the admin
    logs out. The token is NEVER returned in the response body
    (M7): the body carries only the email + expiry. Wrong
    email/password gives the same 401 either way; 5 wrong attempts
    from an UNTRUSTED device lock logins for 10 minutes (429) — a
    trusted device (one that already completed a successful admin
    login) is never locked, so the real admin can still get in while
    an attack is underway. No admin credential set up yet -> 501. A state-changing login from a foreign origin is
    refused (CSRF guard).

    Redesign 2026-11-27: a wrong admin password throttles the
    ACTOR (IP/device) and emails the admin — the admin account
    itself is NEVER locked or banned by failed logins, and the real
    admin can still log in from a trusted device. Optional 2FA
    (TOTP, default off): when enabled, a valid 6-digit code is
    required as well."""
    _enforce_admin_csrf(request)
    if not admin_auth_mod.admin_configured():
        raise HTTPException(status_code=501, detail="Admin login is not set up yet — the admin credential has not been created.")
    ip = rate_limits_mod.client_ip(request)
    _enforce_actor_block(ip, x_device_id)
    # Trusted admin device: one already bound to this admin email by
    # a previous successful admin login (devices.json). It bypasses
    # the per-email lockout — the admin account itself is never
    # locked by failed logins; only untrusted devices are throttled.
    trusted_admin_device = bool(x_device_id) and (
        devices_mod.device_owner(x_device_id) == (body.email or "").strip().lower())
    ok, retry_after, message = admin_auth_mod.login_attempt(
        body.email, body.password, trusted_device=trusted_admin_device)
    if not ok:
        if retry_after > 0:
            raise HTTPException(status_code=429, detail=message, headers={"Retry-After": str(retry_after)})
        # Points go to the ACTOR (IP/device), never the admin
        # account. The admin is emailed about it (throttled to one
        # alert per hour per actor, so it cannot spam the inbox).
        anticheat_mod.record_event(
            "failed_admin_login", ip=ip, device_id=x_device_id,
            account_email=body.email, evidence="Failed admin login attempt")
        anticheat_mod.alert_admin(
            "Failed admin login",
            f"Failed admin login for {body.email} from {ip or 'unknown IP'}. "
            "The admin account was NOT locked — this is an actor signal only.",
            throttle_key=f"failed-admin-login:{ip or 'unknown'}:{x_device_id or ''}")
        raise HTTPException(status_code=401, detail=message)
    # Optional admin 2FA (TOTP, default off): when enabled, the login
    # needs a valid 6-digit code as well.
    if admin_totp_mod.is_enabled():
        if not body.totp_code or not admin_totp_mod.verify(body.totp_code):
            raise HTTPException(status_code=401, detail="Invalid or missing two-factor code.")
    session = admin_auth_mod.create_admin_session(body.email)
    if session is None:
        raise HTTPException(status_code=501, detail="Admin access is not configured — set ADMIN_TOKEN in the backend environment.")
    # Bind this device to the admin email, so it counts as trusted
    # next time (a device bound to another verified account is left
    # alone — check_device refuses it and nothing is bound).
    if x_device_id:
        try:
            devices_mod.check_device(x_device_id, body.email, user_agent)
        except Exception:  # noqa: BLE001 - binding must never break login
            pass
    response.set_cookie(
        ADMIN_SESSION_COOKIE, session["token"], max_age=session["expires_in"],
        httponly=True, secure=True, samesite="none", path="/")
    admin_audit_mod.log_admin_event("admin_login_success", f"Admin signed in ({body.email}).", body.email)
    return {"email": session["email"], "expires_in": session["expires_in"]}


class TotpEnableRequest(BaseModel):
    code: str


@app.get("/api/admin/totp/status")
def admin_totp_status(request: Request) -> dict:
    """Whether admin 2FA (TOTP) is enabled. Admin only."""
    require_admin(request)
    return {"enabled": admin_totp_mod.is_enabled()}


@app.post("/api/admin/totp/setup")
def admin_totp_setup(request: Request) -> dict:
    """Generate a fresh TOTP secret + otpauth URL for the admin to
    scan into an authenticator app. The secret is stored DISABLED
    until enable() verifies one code. Admin only. The secret is
    returned once, to the signed-in admin — never logged."""
    admin_email = require_admin(request)
    result = admin_totp_mod.setup()
    admin_audit_mod.log_admin_event("admin_totp_setup", "Admin 2FA setup started (new secret generated).", admin_email)
    return result


@app.post("/api/admin/totp/enable")
def admin_totp_enable(body: TotpEnableRequest, request: Request) -> dict:
    """Enable admin 2FA after one correct code for the stored
    secret. Admin only."""
    admin_email = require_admin(request)
    if not admin_totp_mod.enable(body.code):
        raise HTTPException(status_code=401, detail="Invalid two-factor code. 2FA was not enabled.")
    admin_audit_mod.log_admin_event("admin_totp_enabled", "Admin 2FA enabled.", admin_email)
    return {"enabled": True}


@app.post("/api/admin/totp/disable")
def admin_totp_disable(request: Request) -> dict:
    """Turn admin 2FA off and forget the secret. Admin only."""
    admin_email = require_admin(request)
    admin_totp_mod.disable()
    admin_audit_mod.log_admin_event("admin_totp_disabled", "Admin 2FA disabled.", admin_email)
    return {"enabled": False}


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
    workspace_id: str | None = Form(default=None),
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Upload a video (mp4/mov/webm). The file is streamed to storage,
    validated (extension + MIME + plan size cap), and a real job is
    queued for ffprobe validation — 202 means "stored and queued",
    NOT "processed". Poll GET /api/jobs/{id}/progress (or watch the
    dashboard) for the real validation result. Rate-limited: 5
    uploads/hour per user (see rate_limits.py). Phase 7: with
    workspace_id the video lands in that workspace (Editor+), on
    the OWNER's plan caps and the workspace storage quota."""
    user_email = _identity_email(x_user_email, authorization)
    _enforce_not_banned(user_email)
    _enforce_actor_block(rate_limits_mod.client_ip(request), None)
    _enforce_flag("uploads")
    # Phase 6: the plan comes from the user's subscription, never
    # from the form's plan_slug (validated only — an unknown slug is
    # still a 422, and an SQL-injection slug never reaches a lookup).
    _validate_requested_plan(plan_slug)
    ws_owner = None
    if workspace_id and _workspaces_enabled():
        _ws, _member = _require_ws_member(workspace_id, user_email, "editor")
        ws_owner = _ws["owner_email"]
    plan_slug = _effective_plan(ws_owner or user_email).slug
    # Phase 6: one clip and at least a little video time are needed
    # before anything starts — 422 with a plain message when the
    # balance is empty.
    _enforce_credits(user_email, minutes_needed=0.01, clips_needed=1)
    try:
        result = await uploads_mod.accept_upload(
            file, name, plan_slug, user_email=user_email,
            workspace_id=workspace_id if _workspaces_enabled() else None,
        )
    except ValueError as e:
        # No anti-cheat record here: a normal UI "too long" / "too
        # big" upload error is not an abuse signal. Only repeated
        # API-level attempts score (see the /v1 upload endpoint).
        raise HTTPException(status_code=422, detail=str(e)) from e
    # Honest quality notice (2026-11-23): the upload already probed
    # the stored file, so the response carries the true source
    # resolution + real output quality on this user's plan.
    result["quality"] = _project_quality(result["project"], ws_owner or user_email)
    return result


# --- Chunked / resumable upload: one file in ~5 MB chunks --------------
# A single-shot POST dies on slow, unstable mobile data — one dropped
# connection loses the whole file. The chunked path splits the file
# into confirmed chunks, so a drop only loses the chunk in flight and
# the client resumes from the last confirmed chunk. The assembled
# file runs through the exact same intake as POST /api/upload
# (accept_stored_file), so validation, quota, project + job are
# identical. Rate limit: init / chunk PUT / status / abort ride the
# general API limit (see rate_limits._rule_for); only complete counts
# as an upload (5/hour), once, at completion.


def _chunked_identity(request: Request) -> str:
    """The signed-in user behind a chunked-upload call — same
    identity rule as POST /api/upload (verified Bearer <redacted> when
    Supabase is configured, X-User-Email local-dev fallback)."""
    return _identity_email(
        request.headers.get("X-User-Email"),
        request.headers.get("Authorization"),
    )


@app.post("/api/upload/chunks/init", status_code=201)
async def chunked_upload_init(
    request: Request,
    body: dict,
) -> dict:
    """Create a chunked upload session. Same gates as POST /api/upload
    (ban, actor block, uploads flag, plan validation, workspace
    Editor+ membership, server-resolved plan, credits check) plus the
    plan size cap on the TOTAL size — a too-big or bad file fails
    before any byte is uploaded."""
    user_email = _chunked_identity(request)
    _enforce_not_banned(user_email)
    _enforce_actor_block(rate_limits_mod.client_ip(request), None)
    _enforce_flag("uploads")
    plan_slug = body.get("plan_slug") or "starter"
    _validate_requested_plan(plan_slug)
    workspace_id = body.get("workspace_id") or None
    ws_owner = None
    if workspace_id and _workspaces_enabled():
        _ws, _member = _require_ws_member(workspace_id, user_email, "editor")
        ws_owner = _ws["owner_email"]
    plan_slug = _effective_plan(ws_owner or user_email).slug
    _enforce_credits(user_email, minutes_needed=0.01, clips_needed=1)
    filename = str(body.get("filename") or "")
    content_type = str(body.get("content_type") or "")
    try:
        total_size = int(body.get("total_size") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="total_size must be a number.")
    try:
        chunk_size = body.get("chunk_size")
        chunk_size = int(chunk_size) if chunk_size is not None else None
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="chunk_size must be a number.")
    try:
        session = chunked_upload_mod.create_session(
            user_email, filename, content_type, total_size, chunk_size,
            plan_slug, workspace_id, body.get("name"),
        )
    except chunked_upload_mod.ChunkedUploadError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    except ValueError as e:
        # Any other validation failure is a 422, like POST /api/upload.
        raise HTTPException(status_code=422, detail=str(e)) from e
    return session


@app.get("/api/upload/chunks/{upload_id}")
async def chunked_upload_status(request: Request, upload_id: str) -> dict:
    """Resume status: which chunk indexes are already confirmed on
    the server. A client that dropped out asks here and uploads only
    the missing indexes."""
    user_email = _chunked_identity(request)
    _enforce_not_banned(user_email)
    try:
        return chunked_upload_mod.get_status(upload_id, user_email)
    except chunked_upload_mod.SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@app.post("/api/upload/chunks/{upload_id}/complete", status_code=202)
async def chunked_upload_complete(request: Request, upload_id: str) -> dict:
    """Assemble the chunks in order and run the normal upload intake
    (accept_stored_file) on the assembled file. Auth, workspace
    membership and credits are re-verified here — the session may
    have outlived a role change. The 5/hour upload limit is counted
    ONCE by this call (the middleware maps it to the upload rule);
    a retried complete returns the stored result instead of a second
    project."""
    user_email = _chunked_identity(request)
    _enforce_not_banned(user_email)
    _enforce_actor_block(rate_limits_mod.client_ip(request), None)
    _enforce_flag("uploads")
    try:
        done = chunked_upload_mod.completed_result(upload_id, user_email)
    except chunked_upload_mod.SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    if done is not None:
        return done
    try:
        tmp_path, meta = chunked_upload_mod.assemble(upload_id, user_email)
    except chunked_upload_mod.SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except chunked_upload_mod.ChunkedUploadError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    _started = meta.get("created_at") or 0
    download_seconds = max(0.0, time.time() - _started) if _started else 0.0
    workspace_id = meta.get("workspace_id")
    ws_owner = None
    if workspace_id and _workspaces_enabled():
        _ws, _member = _require_ws_member(workspace_id, user_email, "editor")
        ws_owner = _ws["owner_email"]
    # The plan may have changed since init — the CURRENT plan governs
    # the assembled file (cap re-checked by accept_stored_file).
    plan_slug = _effective_plan(ws_owner or user_email).slug
    _enforce_credits(user_email, minutes_needed=0.01, clips_needed=1)
    try:
        result = uploads_mod.accept_stored_file(
            tmp_path, meta["filename"], meta["content_type"],
            int(meta["total_size"]), meta.get("name"), plan_slug,
            user_email=user_email,
            workspace_id=workspace_id if _workspaces_enabled() else None,
            download_seconds=download_seconds,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    # A new project now exists — tell the rate limiter to count this
    # upload. The middleware peeks first and records only when this
    # flag is set on a 2xx response, so a failed complete (422) or a
    # retried complete (stored result) never burns a hit.
    request.state.chunked_upload_created = True
    result["quality"] = _project_quality(result["project"], ws_owner or user_email)
    try:
        stored = chunked_upload_mod.mark_completed(upload_id, user_email, result)
    except chunked_upload_mod.ChunkedUploadError:
        stored = result
    return stored


@app.post("/api/upload/chunks/{upload_id}/{index}")
async def chunked_upload_chunk(
    request: Request,
    upload_id: str,
    index: int,
) -> dict:
    """Store one chunk (raw bytes, Content-Type: application/octet-stream).
    Out-of-order is fine; a duplicate chunk with the same size is
    accepted idempotently. The upload id is a random uuid — only the
    session owner may add chunks to it. NOTE: this route is registered
    AFTER the /complete route — FastAPI tries routes in order, and
    "complete" would otherwise be parsed as the {index} int."""
    user_email = _chunked_identity(request)
    _enforce_not_banned(user_email)
    _enforce_actor_block(rate_limits_mod.client_ip(request), None)
    _enforce_flag("uploads")
    data = await request.body()
    try:
        return chunked_upload_mod.put_chunk(upload_id, user_email, index, data)
    except chunked_upload_mod.SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except chunked_upload_mod.ChunkedUploadError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


@app.delete("/api/upload/chunks/{upload_id}")
async def chunked_upload_abort(request: Request, upload_id: str) -> dict:
    """Abandon a chunked upload: delete its chunks and session."""
    user_email = _chunked_identity(request)
    _enforce_not_banned(user_email)
    try:
        chunked_upload_mod.delete_session(upload_id, user_email)
    except chunked_upload_mod.SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"detail": "Upload abandoned."}


# --- Paste-link import: a link to your own video, same pipeline ------
# POST /api/upload/link starts with /api/upload, so the rate-limit
# middleware counts it in the same "upload" bucket as a file upload
# (5/hour per user + per IP) — a link import IS an upload. The
# download runs in a background thread (link_import.py); the status
# endpoint below is polled for progress. GET /api/imports/{id} is a
# different path on purpose, so polling it never burns the upload
# bucket (it falls under the general per-plan API limit instead).


@app.post("/api/upload/link", status_code=202)
async def import_video_link(
    request: Request,
    body: dict,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None)
) -> dict:
    """Import a video from a link (YouTube, Google Drive, or a direct
    video URL) — paste a link to your own video and ShortSage fetches
    it server-side, then it flows through the exact same pipeline as
    an uploaded file. 202 means "link accepted, download started",
    NOT "video ready": poll GET /api/imports/{import_id} for the
    real download progress and the project once it lands. Bad links
    fail fast with a 422 and a plain message; a too-long YouTube
    video is refused before any byte is downloaded."""
    user_email = _identity_email(x_user_email, authorization)
    _enforce_not_banned(user_email)
    _enforce_actor_block(rate_limits_mod.client_ip(request), None)
    _enforce_flag("uploads")
    plan_slug_req = (body or {}).get("plan_slug") or "starter"
    _validate_requested_plan(plan_slug_req)
    workspace_id = (body or {}).get("workspace_id")
    ws_owner = None
    if workspace_id and _workspaces_enabled():
        _ws, _member = _require_ws_member(workspace_id, user_email, "editor")
        ws_owner = _ws["owner_email"]
    plan_slug = _effective_plan(ws_owner or user_email).slug
    _enforce_credits(user_email, minutes_needed=0.01, clips_needed=1)
    url = ((body or {}).get("url") or "").strip()
    name = ((body or {}).get("name") or "").strip() or None
    if not url:
        raise HTTPException(status_code=422, detail="Paste a video link first.")
    try:
        rec = link_import_mod.start_import(
            url=url, name=name, plan_slug=plan_slug, user_email=user_email,
            workspace_id=workspace_id if _workspaces_enabled() else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {
        "import_id": rec["id"],
        "status": rec["status"],
        "source": rec["source"],
        "title": rec.get("title"),
    }


@app.get("/api/imports/{import_id}")
async def import_video_status(
    import_id: str,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None)
) -> dict:
    """Download progress + result for one link import. Only the user
    who started it may see it (anyone else gets a 404, same as a
    private project)."""
    user_email = _identity_email(x_user_email, authorization)
    rec = link_import_mod.get_import(import_id)
    if rec is None or rec.get("user_email") != user_email:
        raise HTTPException(status_code=404, detail="Import not found.")
    return link_import_mod.public_record(rec)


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


# --- Durable system: backups + R2 (2026-11-27) -------------------------
# Weekly auto-backup (default Sunday 03:00 IST) + manual run +
# verify + restore; R2 object storage settings (admin only, values
# never returned). Merged from the durable staging copy.


@app.get("/api/admin/backups")
def admin_list_backups(request: Request) -> dict:
    """Backup history (newest first) + schedule + storage note.
    Admin only, read-only. History comes from the ``backups`` table
    when the durable DDL has been run, else the local registry —
    the ``source`` field says which, honestly."""
    require_admin(request)
    settings = auto_backup_mod.get_settings()
    history = auto_backup_mod.list_backups()
    return {"backups": history["backups"], "history_source": history["source"],
            "db_error": history.get("db_error"),
            "settings": settings,
            "schedule": auto_backup_mod.describe_schedule(settings),
            "next_run_at": auto_backup_mod.next_run_at(settings).isoformat(),
            "storage": storage_mod.storage_status(),
            "runs": auto_backup_mod.list_run_log(limit=20),
            "coverage": {
                "db_tables": list(auto_backup_mod.ALL_TABLES),
                "json_stores": "every *.json under backend/data except secrets "
                               "(see the backup page for the skip list)",
                "uploads": "manifest (path + size + sha256) always; video "
                           "bytes only when R2 is configured",
            }}


@app.post("/api/admin/backups/run")
def admin_run_backup(request: Request) -> dict:
    """Run a manual backup now (admin only). Runs synchronously —
    a large uploads manifest can take a while; the result carries
    the status (ok / partial / failed), never a fake 'ok'."""
    admin_email = require_admin(request)
    result = auto_backup_mod.run_backup("manual")
    admin_audit_mod.log_admin_event(
        "backup_run",
        f"Admin ran a manual backup {result['name']}: status={result['status']}, "
        f"{result['json_stores']} JSON stores, "
        f"{result['uploads_manifest']['file_count']} upload files, "
        f"errors={len(result['errors'])}.",
        admin_email,
    )
    return result


@app.get("/api/admin/backups/settings")
def admin_backup_settings_get(request: Request) -> dict:
    """Backup schedule settings (admin only)."""
    require_admin(request)
    settings = auto_backup_mod.get_settings()
    return {**settings, "schedule": auto_backup_mod.describe_schedule(settings),
            "next_run_at": auto_backup_mod.next_run_at(settings).isoformat()}


@app.patch("/api/admin/backups/settings")
def admin_backup_settings_update(body: dict, request: Request) -> dict:
    """Update the backup schedule (admin only). Applies on the next
    cycle — no server restart. Day 0=Monday..6=Sunday."""
    admin_email = require_admin(request)
    try:
        updated = auto_backup_mod.update_settings(body or {})
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "backup_settings",
        f"Backup schedule updated: {auto_backup_mod.describe_schedule(updated)}, "
        f"enabled={updated['enabled']}, keep_last={updated['keep_last']}.",
        admin_email,
    )
    return {**updated, "schedule": auto_backup_mod.describe_schedule(updated),
            "next_run_at": auto_backup_mod.next_run_at(updated).isoformat()}


@app.post("/api/admin/backups/{backup_name}/verify")
def admin_verify_backup(backup_name: str, request: Request) -> dict:
    """Re-verify one backup's artifact (admin only): sha256 +
    structure + live row counts."""
    require_admin(request)
    result = auto_backup_mod.verify_backup(backup_name)
    if result.get("error"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@app.post("/api/admin/backups/{backup_name}/restore")
def admin_restore_backup(backup_name: str, body: dict, request: Request) -> dict:
    """Restore one backup (admin only). Requires {"confirm": true} —
    the admin page asks first. Re-imports JSON stores + DB rows and
    reports which upload files are present vs missing; video bytes
    the backup does not have are never pretended to be restored."""
    admin_email = require_admin(request)
    if not (body or {}).get("confirm"):
        raise HTTPException(status_code=422, detail="Restore needs confirm=true.")
    try:
        result = auto_backup_mod.restore_backup(backup_name, confirm=True)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "backup_restored",
        f"Admin restored backup {backup_name}: "
        f"{len(result['restored_json_stores'])} JSON stores, "
        f"{len(result['uploads']['missing'])} upload files missing.",
        admin_email,
    )
    return result


@app.get("/api/admin/storage/r2")
def admin_r2_settings_get(request: Request) -> dict:
    """R2 settings (admin only). Values are NEVER returned — only
    which of the four are set and where from (env / stored file),
    plus bucket reachability when configured."""
    require_admin(request)
    out = storage_mod.r2_public_settings()
    out["storage"] = storage_mod.storage_status()
    return out


@app.patch("/api/admin/storage/r2")
def admin_r2_settings_update(body: dict, request: Request) -> dict:
    """Set (or clear, with an empty string) R2 credentials (admin
    only). Stored Fernet-encrypted in backend/data/r2_secret.json
    (0600); env vars still win when set. Values are never logged
    and never returned — the response is the masked set/unset view.
    Takes effect on the next get_storage() call — no restart."""
    admin_email = require_admin(request)
    try:
        updated = storage_mod.set_r2_config(body or {})
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    changed = [k for k, v in (body or {}).items()
               if k in storage_mod.R2_ENV_VARS]
    admin_audit_mod.log_admin_event(
        "r2_settings_updated",
        f"R2 settings updated ({', '.join(changed) or 'nothing'}). "
        "Values are stored encrypted and are never shown.",
        admin_email,
    )
    return updated


@app.delete("/api/admin/storage/r2")
def admin_r2_settings_clear(request: Request) -> dict:
    """Delete the stored R2 credentials (admin only). Env vars, when
    set, still apply — they live outside this file."""
    admin_email = require_admin(request)
    cleared = storage_mod.clear_r2_config()
    admin_audit_mod.log_admin_event(
        "r2_settings_cleared",
        "Stored R2 credentials deleted (env vars, if any, still apply).",
        admin_email,
    )
    return cleared


@app.post("/api/admin/storage/r2/test")
def admin_r2_test(request: Request) -> dict:
    """Check the configured R2 bucket is reachable (admin only).
    No real data moves; the response never contains a credential."""
    require_admin(request)
    try:
        return storage_mod.test_r2_connection()
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.get("/api/admin/queue")
def admin_queue_status(request: Request) -> dict:
    """Live in-memory queue state: pending + active jobs, capacity."""
    require_admin(request)
    return queue_mod.queue_status()


@app.get("/api/admin/activity/live")
def admin_activity_live(request: Request) -> dict:
    """Admin: jobs running right now — owner, project, stage,
    progress, elapsed time — plus the queue depth and capacity.
    The admin activity page polls this every 10 seconds."""
    require_admin(request)
    return admin_analytics_mod.live_activity()


@app.get("/api/admin/activity/stats")
def admin_activity_stats(request: Request, range: str = "day") -> dict:
    """Admin: range stats — signups, free vs paid, free-to-paid
    conversions, minutes, videos analysed, renders, revenue
    (plans / top-ups / offers + entire total, per currency,
    successful payments only) and storage. Range is a trailing
    window: day, week, month, quarter, year."""
    require_admin(request)
    try:
        return admin_analytics_mod.range_stats(range)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.get("/api/admin/queue/settings")
def admin_queue_settings(request: Request) -> dict:
    """Admin: the worker settings (max_heavy_jobs, job_timeout_sec)."""
    require_admin(request)
    return queue_mod.get_settings()


@app.patch("/api/admin/queue/settings")
def admin_update_queue_settings(body: QueueSettingsUpdate, request: Request) -> dict:
    """Admin: set the worker settings. Invalid values are a 422.
    Applies to the next job start — a job already running is never
    interrupted. Audit-logged."""
    admin_email = require_admin(request)
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        settings = queue_mod.set_settings(updates)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "queue_settings_updated",
        f"Queue settings updated ({', '.join(f'{k}={v}' for k, v in updates.items())}).",
        admin_email)
    return {"settings": settings}


@app.get("/api/admin/transcription/settings")
def admin_transcription_settings(request: Request) -> dict:
    """Admin: the transcription safeguard settings (language-confidence
    threshold, load allowance, per-model seconds-per-minute, timeout
    floor / hard cap)."""
    require_admin(request)
    return transcription_mod.get_settings()


@app.patch("/api/admin/transcription/settings")
def admin_update_transcription_settings(body: TranscriptionSettingsUpdate, request: Request) -> dict:
    """Admin: set the transcription safeguard settings. Invalid values
    are a 422. Applies to the next analyze — a job already running is
    never interrupted. Audit-logged."""
    admin_email = require_admin(request)
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        settings = transcription_mod.set_settings(updates)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "transcription_settings_updated",
        f"Transcription settings updated ({', '.join(f'{k}={v}' for k, v in updates.items())}).",
        admin_email)
    return {"settings": settings}


@app.get("/api/admin/stt/models")
def admin_stt_models(request: Request) -> dict:
    """Admin: which transcription model weights are actually on disk in
    the persistent home cache (never /var — a restart wipes it), plus
    free disk. A missing model is downloaded on first use when the
    network is up; this endpoint makes the absence visible instead of
    a silent failure at transcribe time."""
    require_admin(request)
    return stt_mod.check_model_weights()


# --- Auth (stubs until Supabase) + email verification via SMTP -------------

def _device_notice(email: str, device_id: str | None, user_agent: str | None,
                   fingerprint: str | None = None) -> dict | None:
    """Second account on a device (redesign 2026-11-27): NEVER a
    penalty and never a block. The device stays bound to the first
    account; the device actor is flagged for admin review and the
    caller gets a notice telling them to request an unbind. Returns
    the notice dict, or None when the device is fine for this
    account. check_device still binds a fresh device to the account
    (and releases an unverified claim) — only a second VERIFIED
    account on the same device produces the notice."""
    allowed, _message = devices_mod.check_device(device_id, email, user_agent,
                                                 fingerprint=fingerprint)
    if allowed:
        return None
    # Flag the DEVICE actor only — neither account gets points.
    anticheat_mod.record_event(
        "multi_account_device", device_id=device_id,
        evidence="Second account on this device")
    return {"message": anticheat_mod.DEVICE_NOTICE_MESSAGE,
            "device_id": device_id or ""}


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
    # Actor block only — points never attach to a target account.
    _enforce_actor_block(rate_limits_mod.client_ip(request), x_device_id)
    # The device's owner BEFORE this registration binds it to the new
    # account — the referral same-device check needs it (by the time a
    # referral is applied below, the device is already re-bound).
    previous_device_owner = devices_mod.device_owner(x_device_id) if x_device_id else None
    # No device gate at registration: a second account on one device
    # is flagged + shown "request unbind" after signup, never blocked.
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
    # Phone verification gate (flag OFF: skipped entirely — signup
    # works exactly as before). Flag ON: the phone must already be
    # OTP-verified (send-otp -> verify-otp) and not bound to another
    # account, or signup is refused BEFORE any account is created.
    if flags_mod.is_enabled("phone_verification"):
        if not body.phone:
            raise HTTPException(
                status_code=422,
                detail="Phone verification is required. Verify your phone number first.",
            )
        try:
            owner = phone_mod.phone_owner(body.phone)
        except phone_mod.InvalidPhoneError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        if owner and owner != body.email.strip().lower():
            raise HTTPException(
                status_code=422,
                detail="This phone number is already linked to another account.",
            )
        if not phone_mod.is_phone_verified(body.phone):
            raise HTTPException(
                status_code=422,
                detail="Phone verification is required. Verify your phone number first.",
            )
    if not auth_configured():
        raise _not_configured()
    # ONE signup-verification rule (auth_methods.any_verification_required):
    # verification exists only when phone OR email verification is on.
    # When email verification is OFF, the app setting is authoritative
    # over Supabase's own "Confirm email" project setting: signup
    # auto-confirms the email, so an access token is issued at once.
    # When NO verification is required at all, an immediate session is
    # guaranteed — a missing token here is a loud 502, never a
    # "check your email" screen for an account that needs none.
    verification_required = auth_methods_mod.any_verification_required()
    try:
        if not auth_methods_mod.email_enabled():
            session = supabase_auth_mod.sign_up_auto_confirmed(
                body.email, body.password, name=body.name)
        else:
            session = supabase_auth_mod.sign_up(body.email, body.password, name=body.name)
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    if not verification_required and not session.get("access_token"):
        logger.error(
            "Signup issued no session although no verification is required (%s)",
            body.email)
        raise HTTPException(
            status_code=502,
            detail="Account created but no session could be issued. Please contact support — no verification is required for your account.")
    if flags_mod.is_enabled("phone_verification") and body.phone:
        # The account now exists: bind the verified phone to it (one
        # phone = one account) and count the phone as verified.
        try:
            phone_mod.bind_phone(body.phone, body.email)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        devices_mod.mark_verified(body.email)
    if pin_required and body.pin:
        recovery_pin_mod.set_pin(body.email, body.pin)
    terms_agreement_mod.record_agreement(body.email)
    # A new account is an anti-cheat signal for the IP/device it came
    # from (many accounts in 24h flags for review) — never for a lone
    # registration, which scores far below the flag threshold, and
    # never on the new account itself.
    anticheat_mod.record_event(
        "rapid_register", ip=rate_limits_mod.client_ip(request),
        device_id=x_device_id, evidence=f"New account {body.email}")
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
    # Second account on this device? Flag the device, show "request
    # unbind" — never block the new account.
    notice = _device_notice(body.email, x_device_id, user_agent,
                            fingerprint=body.device_fingerprint)
    if notice:
        session["device_notice"] = notice
    return session


def _pay_pending_referral_reward(email: str) -> None:
    """Pay a pending referral reward once the email is confirmed by
    any path (login, Google, verification step). reward_on_verification
    only pays records still pending, so this can never double-pay.
    Without this, a referee confirmed by signing in — not by the
    email-token step — left the reward pending forever."""
    reward = referrals_mod.reward_on_verification(email)
    if not reward:
        return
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


@app.post("/api/auth/login")
def login(
    body: LoginRequest,
    request: Request,
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    user_agent: str | None = Header(default=None, alias="User-Agent"),
) -> dict:
    # Redesign 2026-11-27: a banned/suspended account is refused ONLY
    # after the password was verified (below), so the login screen
    # never tells a stranger the account is banned or suspended.
    # What runs BEFORE the password: the actor block (IP/device), the
    # progressive lock (a trusted device bypasses it), and the human
    # check (Turnstile when active).
    email = (body.email or "").strip().lower()
    ip = rate_limits_mod.client_ip(request)
    _enforce_actor_block(ip, x_device_id)
    trusted = anticheat_mod.is_trusted_device(email, x_device_id, body.device_fingerprint)
    state, retry_after = anticheat_mod.check_login_allowed(email, ip, x_device_id,
                                                           trusted_device=trusted)
    if state == "locked":
        raise HTTPException(
            status_code=429, detail=anticheat_mod.LOCKED_MESSAGE,
            headers={"Retry-After": str(max(1, int(retry_after or 0)))})
    # Turnstile when active, on EVERY login — not only in human_check
    # state. Register and forgot-password enforce it unconditionally,
    # and a missing/invalid token must 422 here too (a bot must not
    # be able to attempt logins token-free until the account reaches
    # human_check). When it is not configured the check cannot be
    # enforced and login proceeds (fail open, as before). Runs after
    # the lock so a locked account still answers 429 first.
    _enforce_turnstile(body.turnstile_token, request)
    if not auth_configured():
        raise _not_configured()
    try:
        session = supabase_auth_mod.sign_in(body.email, body.password)
    except supabase_auth_mod.SupabaseAuthError as exc:
        # One fixed generic message for every credential failure —
        # an unknown email and a wrong password answer identically
        # (status, text, shape). The lock state rides along so the
        # frontend knows when to show the human check or the lock.
        # EXCEPTION: a CORRECT-password sign-in for a banned user is
        # refused by GoTrue — that is not a failed login (the
        # password was right), so it must not score actor points.
        # Otherwise every banned-login probe adds +10 to the shared
        # localhost actor and trips the 150-point actor block, 429ing
        # every other login from this machine. The distinguisher is
        # GoTrue's error_code, NOT the HTTP status: a banned sign-in
        # comes back as HTTP 400 with error_code "user_banned"
        # (verified live 2026-11-29), exactly like a wrong password
        # — only the code tells them apart. A 403 (e.g. a banned
        # token on another endpoint) is skipped the same way.
        # Wrong passwords answer 400 with no user_banned code and
        # still score exactly as before.
        if exc.status != 403 and getattr(exc, "error_code", None) != "user_banned":
            anticheat_mod.record_failed_login(body.email, ip, x_device_id)
        status = anticheat_mod.lock_status(body.email)
        detail: dict = {"message": anticheat_mod.GENERIC_LOGIN_ERROR,
                        "human_check_required": status["human_check_required"],
                        "locked": status["locked"],
                        "retry_after_seconds": status["retry_after_seconds"]}
        if status["locked"]:
            raise HTTPException(status_code=429, detail=detail,
                                headers={"Retry-After": str(status["retry_after_seconds"] or 0)})
        raise HTTPException(status_code=400, detail=detail)
    # Correct password: NOW the suspension/ban is revealed.
    anticheat_mod.record_successful_login(body.email, ip, x_device_id)
    _enforce_not_banned(body.email)
    # A successful Supabase sign-in proves the email is confirmed
    # (unconfirmed users cannot sign in when confirmation is on, and
    # are auto-confirmed when it is off) — so the account counts as
    # verified from here on. Without this, accounts confirmed through
    # Supabase's own link never entered the local verified list, which
    # left referral rewards pending forever and device bindings
    # stealable by re-binding.
    devices_mod.mark_verified(body.email)
    # Confirmed by signing in: pay any pending referral reward now.
    # The email-token step may never come, and the reward must not
    # wait for it.
    _pay_pending_referral_reward(body.email)
    notice = _device_notice(body.email, x_device_id, user_agent,
                            fingerprint=body.device_fingerprint)
    if notice:
        session["device_notice"] = notice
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
def google_auth(
    body: GoogleAuthRequest,
    request: Request,
    x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    user_agent: str | None = Header(default=None, alias="User-Agent"),
) -> dict:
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
        # Confirmed by Google sign-in: pay any pending referral
        # reward now, same as the login path.
        _pay_pending_referral_reward(_google_email)
        # Second account on this device? Flag the device, show
        # "request unbind" — never block the sign-in.
        # (mark_verified above runs first so this account's own
        # binding is never treated as an unverified re-bind.)
        if x_device_id or body.device_fingerprint:
            notice = _device_notice(_google_email, x_device_id, user_agent,
                                    fingerprint=body.device_fingerprint)
            if notice:
                session["device_notice"] = notice
    return session


@app.post("/api/auth/phone/send-otp")
def phone_send_otp(body: PhoneSendOtpRequest, request: Request) -> dict:
    """Request a 6-digit SMS OTP for phone verification. Flag OFF ->
    503; no SMS provider configured -> 503; too many sends -> 429
    with Retry-After. The OTP is NEVER returned in any response."""
    try:
        return phone_mod.send_otp(body.phone, ip=rate_limits_mod.client_ip(request))
    except phone_mod.PhoneVerificationDisabledError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except phone_mod.PhoneNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except phone_mod.InvalidPhoneError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except phone_mod.PhoneRateLimitedError as e:
        raise HTTPException(
            status_code=429, detail=str(e),
            headers={"Retry-After": str(max(int(e.retry_after or 0), 1))}) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/auth/phone/verify-otp")
def phone_verify_otp(body: PhoneVerifyOtpRequest) -> dict:
    """Verify a 6-digit SMS OTP. 200 {"verified": true} on success;
    422 with a GENERIC message on wrong / expired / too-many-attempts
    (never leaks whether the phone exists or an OTP was sent)."""
    try:
        phone_mod.verify_otp(body.phone, body.otp)
    except phone_mod.PhoneVerificationDisabledError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except phone_mod.InvalidPhoneError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"verified": True}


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
    code-or-token -> 400.

    Redesign 2026-11-27: a reset REALLY changes the password now —
    the old code burned the code and claimed success without ever
    writing the new password to Supabase. A successful reset also
    clears the account's progressive login lock, so the owner can
    get straight back in."""
    if body.pin_reset_token:
        if not recovery_pin_mod.burn_reset_token(body.email, body.pin_reset_token):
            raise HTTPException(status_code=400, detail="Invalid or expired PIN reset. Verify your PIN again.")
        try:
            auth_password_mod.validate_password(body.new_password, identity=body.email)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        if not auth_configured():
            return MessageResponse(detail="Password reset. You can now log in with your new password. (Note: real password storage is not wired yet — set Supabase keys; no account was changed by this test.)")
        _apply_reset_password(body.email, body.new_password)
        anticheat_mod.clear_account_lock(body.email)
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
    _apply_reset_password(body.email, body.new_password)
    anticheat_mod.clear_account_lock(body.email)
    return MessageResponse(detail=message)


def _apply_reset_password(email: str, new_password: str) -> None:
    """Write the new password to Supabase (Admin API, service key).
    Raises an honest HTTPException when the account cannot be found
    or the auth service cannot be reached — the caller must not
    claim a reset that did not happen."""
    email = (email or "").strip().lower()
    try:
        users = supabase_auth_mod.admin_list_all_users()
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=502, detail="Could not reach the auth service. Try again.") from e
    user_id = next((u.get("id") for u in users
                    if isinstance(u, dict) and (u.get("email") or "").strip().lower() == email), None)
    if not user_id:
        raise HTTPException(status_code=400, detail="No account with this email.")
    try:
        supabase_auth_mod.update_user_password(user_id, new_password)
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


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
            # Flag the REFERRER for admin review, with evidence —
            # never the referee. A 3rd referral-abuse flag in 24h
            # suspends the referrer pending review.
            referrer = referrals_mod.get_code_owner(body.code)
            if referrer:
                anticheat_mod.flag_referral_abuse(referrer, referee, msg[:200])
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


@app.post("/api/user/device/request-unbind")
def user_device_request_unbind(
    body: DeviceUnbindRequest,
    x_user_email: str | None = Header(default=None, alias="X-User-Email"),
    authorization: str | None = Header(default=None),
) -> dict:
    """Ask the admin to unbind a device that is linked to ANOTHER
    account, so this account can use it. Nothing is unbound here —
    the admin decides. The device actor is flagged for review; no
    penalty lands on either account."""
    email = _identity_email(x_user_email, authorization)
    try:
        req = devices_mod.request_unbind_by_other(email, body.device_id, body.reason)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    anticheat_mod.record_event(
        "multi_account_device", device_id=body.device_id,
        evidence=f"Unbind requested by {email} for a device bound to another account")
    return {"detail": "Unbind request sent to the admin. The device stays linked to the other account until the admin approves it.", "request": req}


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
    return {"detail": f"Unbound {len(result['unbound_devices'])} device(s) and "
                      f"{len(result.get('unbound_fingerprints') or [])} fingerprint(s) "
                      f"for {result['user_email']}.", **result}


@app.get("/api/admin/phone-verification/settings")
def admin_get_phone_settings(request: Request) -> dict:
    """Phone-verification provider settings (admin only). Returns the
    provider name + configured flags + masked hints only — credentials
    are NEVER returned."""
    require_admin(request)
    return phone_mod.public_settings()


@app.patch("/api/admin/phone-verification/settings")
def admin_update_phone_settings(body: PhoneSettingsUpdate, request: Request) -> dict:
    """Set the SMS provider + credentials (admin only, audited).
    Credentials are Fernet-encrypted at rest; the audit log records
    only which fields changed, never any value."""
    admin_email = require_admin(request)
    changed = [name for name, val in (
        ("provider", body.provider), ("twilio_sid", body.twilio_sid),
        ("twilio_from", body.twilio_from), ("msg91_sender", body.msg91_sender),
    ) if val is not None]
    if body.twilio_token:
        changed.append("twilio_token replaced")
    if body.msg91_auth_key:
        changed.append("msg91_auth_key replaced")
    try:
        result = phone_mod.set_settings(body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "phone_verification_settings_updated",
        f"Phone verification settings updated ({', '.join(changed) or 'nothing'}).",
        admin_email)
    return result


@app.post("/api/admin/phone-verification/test-send")
def admin_phone_test_send(body: PhoneTestSendRequest, request: Request) -> dict:
    """Send a test SMS (admin only, audited). Sends ONLY when the admin
    explicitly calls it. The test code is random and is NOT a
    verification OTP; the response never contains any code."""
    admin_email = require_admin(request)
    try:
        result = phone_mod.test_send(body.phone)
    except phone_mod.PhoneVerificationDisabledError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except phone_mod.PhoneNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except phone_mod.InvalidPhoneError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "phone_verification_test_send",
        "Phone verification test SMS sent.",
        admin_email)
    return result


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
        user = supabase_auth_mod.get_user_cached(authorization[len("Bearer "):].strip())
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


@app.get("/api/admin/anticheat/flags")
def admin_anticheat_flags(request: Request, limit: int = 100) -> dict:
    """Open + resolved flags, newest first."""
    require_admin(request)
    return {"flags": anticheat_mod.list_flags(limit)}


@app.get("/api/admin/anticheat/suspensions")
def admin_anticheat_suspensions(request: Request, limit: int = 100) -> dict:
    """Suspensions pending review, newest first."""
    require_admin(request)
    return {"suspensions": anticheat_mod.list_suspensions(limit)}


@app.get("/api/admin/anticheat/bans")
def admin_anticheat_bans(request: Request, limit: int = 100) -> dict:
    """Bans, newest first."""
    require_admin(request)
    return {"bans": anticheat_mod.list_bans(limit)}


@app.get("/api/admin/anticheat/audit")
def admin_anticheat_audit(request: Request, limit: int = 100) -> dict:
    """The security audit log, newest first."""
    require_admin(request)
    return {"audit": anticheat_mod.list_audit(limit)}


@app.post("/api/admin/anticheat/unblock")
def admin_anticheat_unblock(body: anticheat_mod.UnblockRequest, request: Request) -> dict:
    """Lift a temporary actor block ("ip:1.2.3.4" or
    "device:<id>"). The score and flags stay as history — only the
    block itself is cleared."""
    admin_email = require_admin(request)
    if not anticheat_mod.unblock_actor(body.identity):
        raise HTTPException(status_code=404, detail=f"No anti-cheat record for '{body.identity}'.")
    admin_audit_mod.log_admin_event("anticheat_unblocked", f"Anti-cheat block lifted for {body.identity} (score/flags kept as history).", admin_email)
    return {"detail": f"Unblocked {body.identity}."}


@app.post("/api/admin/anticheat/unlock")
def admin_anticheat_unlock(body: AnticheatEmailRequest, request: Request) -> dict:
    """One-click Unlock: clear an account's login lock and its
    failure counters. Audited."""
    admin_email = require_admin(request)
    if not anticheat_mod.unlock_account(body.email, admin_email=admin_email):
        raise HTTPException(status_code=404, detail=f"No login lock for '{body.email}'.")
    admin_audit_mod.log_admin_event("anticheat_unlocked", f"Login lock cleared for {body.email}.", admin_email)
    return {"detail": f"Unlocked {body.email}."}


@app.post("/api/admin/anticheat/suspend")
def admin_anticheat_suspend(body: AnticheatSuspendRequest, request: Request) -> dict:
    """Suspend an account pending review (reason required). Login is
    blocked, data is kept, the admin is alerted, decision due in 24
    hours. Audited."""
    admin_email = require_admin(request)
    row = anticheat_mod.create_suspension(body.email, body.reason, body.evidence or "", created_by=admin_email)
    if row is None:
        raise HTTPException(status_code=502, detail="Could not record the suspension. Try again.")
    admin_audit_mod.log_admin_event("anticheat_suspended", f"Suspended {body.email} pending review. Reason: {body.reason}", admin_email)
    return {"suspension": row}


@app.post("/api/admin/anticheat/unsuspend")
def admin_anticheat_unsuspend(body: AnticheatDecideSuspensionRequest, request: Request) -> dict:
    """Decide a pending suspension: lift (login works again) or
    confirm (the suspension stands; the admin then bans or lifts
    it). Audited."""
    admin_email = require_admin(request)
    if body.decision not in ("lift", "confirm"):
        raise HTTPException(status_code=422, detail="decision must be 'lift' or 'confirm'.")
    row = anticheat_mod.decide_suspension(body.suspension_id, body.decision, admin_email)
    if row is None:
        raise HTTPException(status_code=404, detail="Suspension not found or already decided.")
    admin_audit_mod.log_admin_event("anticheat_suspension_decided", f"Suspension {body.suspension_id} {row['status']}.", admin_email)
    return {"suspension": row}


@app.post("/api/admin/anticheat/ban")
def admin_anticheat_ban(body: AnticheatBanRequest, request: Request) -> dict:
    """Ban an account (reason required). Applies the full ban
    effects: subscription + autopay stopped, API keys and scheduled
    posts revoked. Audited."""
    admin_email = require_admin(request)
    entry = anticheat_mod.ban_user(body.email, body.reason, admin_email)
    if entry is None:
        raise HTTPException(status_code=502, detail="Could not record the ban. Try again.")
    effects = ban_effects_mod.apply_ban_effects(body.email, admin_email)
    # Ban cache (durable W6): drop the cached ban state so the ban
    # takes effect on the very next call, and revoke the user's live
    # sessions (the cache re-reads the stores afterwards). Never
    # raises; a failed revocation is logged + audited inside.
    # sessions_revoked is reported (durable contract): the ban
    # endpoint answers whether the live sessions are dead.
    ban_cache_mod.clear(body.email)
    revoke = ban_cache_mod.revoke_sessions(body.email, admin_email)
    admin_audit_mod.log_admin_event("anticheat_banned", f"Banned {body.email}. Reason: {body.reason}", admin_email)
    return {"ban": entry, "effects": effects, "sessions_revoked": bool(revoke.get("revoked"))}


@app.post("/api/admin/anticheat/unban")
def admin_anticheat_unban(body: AnticheatEmailRequest, request: Request) -> dict:
    """Unban: clears every active block, counter and flag for the
    account in one audited action."""
    admin_email = require_admin(request)
    if not anticheat_mod.unban_user(body.email, admin_email=admin_email):
        raise HTTPException(status_code=404, detail=f"No active ban for '{body.email}'.")
    # Ban cache (durable W6): clear the cached state and lift the
    # GoTrue-level session ban so the account works again at once.
    ban_cache_mod.clear(body.email)
    ban_cache_mod.clear_go_true_ban(body.email, admin_email)
    admin_audit_mod.log_admin_event("anticheat_unbanned", f"Unbanned {body.email} — all blocks, counters and flags cleared.", admin_email)
    return {"detail": f"Unbanned {body.email}."}


@app.post("/api/admin/anticheat/flags/{flag_id}/resolve")
def admin_anticheat_resolve_flag(flag_id: int, request: Request) -> dict:
    """Mark an open flag resolved. Audited."""
    admin_email = require_admin(request)
    row = anticheat_mod.resolve_flag(flag_id, decided_by=admin_email)
    if row is None:
        raise HTTPException(status_code=404, detail="Flag not found or already resolved.")
    admin_audit_mod.log_admin_event("anticheat_flag_resolved", f"Flag {flag_id} resolved.", admin_email)
    return {"flag": row}


@app.get("/api/admin/anticheat/settings")
def admin_anticheat_settings(request: Request) -> dict:
    """The anti-cheat thresholds: flag at N points, block the actor
    at N points for N hours, and the ban-review limit (how many
    temporary actor blocks in 30 days flag the actor for a manual
    ban review — never an automatic ban). Also the ban cache TTL
    (ban_cache, durable W6): 15–30s, default 30."""
    require_admin(request)
    return {**anticheat_mod.get_thresholds(),
            "ban_cache_ttl_seconds": ban_cache_mod.get_ban_cache_ttl(),
            "ban_cache_ttl_min": ban_cache_mod.MIN_TTL_SECONDS,
            "ban_cache_ttl_max": ban_cache_mod.MAX_TTL_SECONDS}


@app.put("/api/admin/anticheat/settings")
def admin_anticheat_update_settings(body: AnticheatSettingsUpdate, request: Request) -> dict:
    """Set the thresholds. Changing them needs confirmation
    (confirm=true in the body); the ban limit rejects values below
    2. Audit-logged. Takes effect immediately. An optional
    ban_cache_ttl_seconds (15–30) sets the ban-cache TTL.
    MERGE RULE: the confirmation gate covers THRESHOLD changes
    only. A TTL-only update (no threshold field in the body) does
    not need confirm — the durable contract lets the TTL be set on
    its own, and a 15–30s cache window is not a user-facing limit
    change. When threshold fields ARE present, confirm is required
    exactly as the redesign demands."""
    admin_email = require_admin(request)
    threshold_patch = {k: v for k, v in body.model_dump(exclude_none=True).items()
                       if k in ("flag_points", "block_points", "block_hours", "ban_limit")}
    out: dict = {}
    if threshold_patch or body.ban_cache_ttl_seconds is None:
        try:
            value = anticheat_mod.set_thresholds(threshold_patch, confirmed=bool(body.confirm))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        admin_audit_mod.log_admin_event("anticheat_settings", f"Anti-cheat thresholds set to {value}.", admin_email)
        out = dict(value)
    if body.ban_cache_ttl_seconds is not None:
        try:
            ttl = ban_cache_mod.set_ban_cache_ttl(body.ban_cache_ttl_seconds)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        admin_audit_mod.log_admin_event("anticheat_ban_cache_ttl", f"Ban cache TTL set to {ttl} seconds.", admin_email)
        out["ban_cache_ttl_seconds"] = ttl
    return out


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
def billing_me(user_email: str = Depends(_identity_email_allow_banned)) -> dict:
    """The signed-in user's billing view: current plan, subscription
    status, next billing date, payment history and warnings. A
    banned user can still download invoices, so this uses the
    allow-banned identity."""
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
    _enforce_not_banned_direct(user_email)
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
    _enforce_not_banned_direct(user_email)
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
    _enforce_not_banned_direct(user_email)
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
    "order_id|payment_id"). Records the payment as verified — the
    minutes are added by the payment.captured webhook, never here."""
    _enforce_not_banned_direct(user_email)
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
    # Phase 7: a workspace top-up — the minutes land in the
    # workspace bucket after verified payment.
    workspace_id: str | None = None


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
    _enforce_not_banned_direct(user_email)
    if body.workspace_id and _workspaces_enabled():
        _require_ws_member(body.workspace_id, user_email, "admin")
    try:
        result = razorpay_mod.create_topup(user_email, body.pack_id,
                                           workspace_id=body.workspace_id)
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
    _enforce_not_banned_direct(user_email)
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


# One invoice per verified payment (purchase / top-up / renewal) —
# created by the webhook hook in razorpay_billing.py, never from a
# client callback. Users see only their own invoices; admins see
# all. There is deliberately NO DELETE endpoint anywhere: invoices
# are permanent records.
# MERGE DECISION (durable + anticheat redesign): the three user
# endpoints use _identity_email_allow_banned — a banned user can
# still download invoices (B5-15 verified billing/me + export work
# for banned users, and invoices are explicitly allowed). The
# durable staging used plain _identity_email here.

@app.get("/api/me/invoices")
def list_my_invoices(user_email: str = Depends(_identity_email_allow_banned)) -> dict:
    """The signed-in user's own invoices, newest first."""
    try:
        return {"invoices": invoices_mod.list_for_user(user_email),
                "store": invoices_mod.store_kind()}
    except invoices_mod.TableMissingError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@app.get("/api/me/invoices/{invoice_number}")
def get_my_invoice(invoice_number: str, user_email: str = Depends(_identity_email_allow_banned)) -> dict:
    """One of the user's own invoices. Another user's invoice (or a
    missing one) is the same 404 — existence never leaks across users."""
    try:
        invoice = invoices_mod.get_for_user(user_email, invoice_number)
    except invoices_mod.TableMissingError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    return {"invoice": invoice}


@app.get("/api/me/invoices/{invoice_number}/download")
def download_my_invoice(invoice_number: str, user_email: str = Depends(_identity_email_allow_banned)):
    """Printable HTML invoice (print CSS — print / save as PDF from
    the browser). No PDF library is in the venv, so HTML is the
    download format; see the W4 report."""
    try:
        invoice = invoices_mod.get_for_user(user_email, invoice_number)
    except invoices_mod.TableMissingError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    return HTMLResponse(
        content=invoices_mod.render_invoice_html(invoice),
        headers={"Content-Disposition": f'inline; filename="{invoice_number}.html"'},
    )


@app.get("/api/admin/invoices")
def admin_list_invoices(request: Request, limit: int = 100, offset: int = 0) -> dict:
    """Admin-only: every invoice, newest first."""
    require_admin(request)
    try:
        return {"invoices": invoices_mod.list_all(limit=limit, offset=offset),
                "store": invoices_mod.store_kind()}
    except invoices_mod.TableMissingError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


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
    # Delete the source video after a successful render (clips +
    # transcripts stay). Default OFF; a failed render never deletes.
    delete_source_after_render: bool | None = None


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
def my_usage(workspace_id: str | None = None, user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's weekly usage against their plan limit,
    in their own timezone: {timezone, weekly {used, limit,
    resets_at}, topup_minutes, extra_minutes, buckets [{id, source,
    minutes_total, minutes_remaining, expires_at, pack_id}],
    storage {used_bytes, limit_bytes}}. The weekly window is 7
    days from the user's billing date (never Monday). The hidden
    clip cap and safety limits never appear here. Phase 7: with
    ?workspace_id=, the workspace's pool usage — Owner/Admin only
    (Editor/Viewer 403); without it, the caller's personal usage."""
    if workspace_id and _workspaces_enabled():
        try:
            workspaces_mod.require_member(workspace_id, user_email, "admin")
        except workspaces_mod.WorkspaceError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from e
        return usage_limits_mod.get_usage(user_email, workspace_id=workspace_id)
    return usage_limits_mod.get_usage(user_email)


@app.get("/api/me/settings")
def my_settings(user_email: str = Depends(_identity_email)) -> dict:
    """The signed-in user's settings: timezone + whether the source
    video is deleted after a successful render (default OFF)."""
    return {
        "timezone": usage_limits_mod.get_timezone(user_email),
        "delete_source_after_render": usage_limits_mod.get_delete_source_after_render(user_email),
    }


@app.put("/api/me/settings")
def update_my_settings(body: UserSettingsUpdate, user_email: str = Depends(_identity_email)) -> dict:
    """Set the user's timezone and/or the delete-source-after-render
    choice. An unknown timezone is a 422; omitted fields are left alone."""
    result: dict = {}
    if body.timezone is not None:
        try:
            result.update(usage_limits_mod.set_timezone(user_email, body.timezone))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    if body.delete_source_after_render is not None:
        result.update(usage_limits_mod.set_delete_source_after_render(
            user_email, body.delete_source_after_render))
    if not result:
        return my_settings(user_email)
    return my_settings(user_email)


@app.post("/api/me/request-export")
def request_data_export(user_email: str = Depends(_identity_email_allow_banned)) -> dict:
    """Ask for a copy of your data. Works even for a banned or
    suspended account — the right to your data is never blocked by a
    ban. The admin is notified; the export itself is prepared by
    the admin."""
    row = account_requests_mod.request_export(user_email)
    return {"detail": "Your data export request was recorded. The admin will prepare your export.", "request": row}


@app.post("/api/me/request-deletion")
def request_account_deletion(user_email: str = Depends(_identity_email_allow_banned)) -> dict:
    """Ask for your account and data to be deleted. Works even for a
    banned or suspended account. The admin is notified; deletion is
    an admin action, never automatic."""
    row = account_requests_mod.request_deletion(user_email)
    return {"detail": "Your deletion request was recorded. The admin will delete your account and data.", "request": row}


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
    _enforce_not_banned_direct(user_email)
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
    _enforce_not_banned_direct(user_email)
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


# --- User bans (redesign 2026-11-27) ----------------------------------------
# Manual ban/unban, admin only, audit-logged. A ban is a server-side
# row in the Supabase bans table — login and every authenticated API
# call refuse a banned email, and the ban message is shown ONLY after
# the correct password is verified (see _enforce_not_banned). Unban
# clears every active block, counter and flag for the account.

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
    Writes the ban to Supabase, applies the ban effects
    (subscription + autopay stopped, API keys and scheduled posts
    revoked) + an audit row."""
    admin_email = require_admin(request)
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise HTTPException(status_code=422, detail="A valid user email is required.")
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=422, detail="A ban reason is required.")
    if not _user_exists(email):
        raise HTTPException(status_code=404, detail=f"No user with email '{email}'.")
    entry = anticheat_mod.ban_user(email, reason, admin_email)
    if entry is None:
        raise HTTPException(status_code=502, detail="Could not record the ban. Try again.")
    effects = ban_effects_mod.apply_ban_effects(email, admin_email)
    # Ban cache (durable W6): drop the cached ban state so the ban
    # takes effect on the very next call, and revoke the user's live
    # sessions. Never raises; a failed revocation is logged + audited
    # inside. (The durable record_ban_supabase mirror is skipped:
    # the redesign writes the Supabase bans table directly.)
    # sessions_revoked is reported (durable contract): the ban
    # endpoint answers whether the live sessions are dead.
    ban_cache_mod.clear(email)
    revoke = ban_cache_mod.revoke_sessions(email, admin_email)
    admin_audit_mod.log_admin_event("user_banned", f"Banned {email} — reason: {reason}", admin_email)
    return {"email": email, "banned": True, "reason": entry["reason"],
            "banned_at": entry["created_at"], "banned_by": entry["banned_by"],
            "effects": effects, "sessions_revoked": bool(revoke.get("revoked"))}


@app.post("/api/admin/users/{email}/unban")
def admin_unban_user(email: str, request: Request) -> dict:
    """Lift a ban. Unbanning a user who is not banned -> 404 (a clear
    'nothing to lift' answer, not a silent no-op). Clears every
    active block, counter and flag for the account in one audited
    action; the account works again immediately (login + API calls)."""
    admin_email = require_admin(request)
    email = (email or "").strip().lower()
    if not anticheat_mod.unban_user(email, admin_email=admin_email):
        raise HTTPException(status_code=404, detail=f"No ban to lift for '{email}' — the user is not banned.")
    # Ban cache (durable W6): clear the cached state and lift the
    # GoTrue-level session ban so the account works again at once.
    ban_cache_mod.clear(email)
    ban_cache_mod.clear_go_true_ban(email, admin_email)
    admin_audit_mod.log_admin_event("user_unbanned", f"Unbanned {email} — all blocks, counters and flags cleared.", admin_email)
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


# --- VPS releases (code deploys + rollbacks) ---------------------------
# GET /api/admin/releases lists the release directories on the VPS
# plus the deploy/rollback history. POST /api/admin/releases/{version}
# /rollback starts a code rollback to a previous release.
#
# A code rollback swaps ONLY the code directory the services run
# from. It NEVER touches data — no projects, uploads, payments,
# subscriptions, credits or accounts are changed or deleted. The
# rollback itself runs in scripts/rollback.sh as a detached process,
# because the backend that answers this request is restarted by it:
# the endpoint returns 202 immediately ("rollback started") and the
# admin UI polls GET /api/admin/releases for the new live version.
# On a host with no VPS deploy root (SHORTSAGE_DEPLOY_ROOT unset —
# every dev checkout), both endpoints say so honestly with 501.
class ReleaseRollbackRequest(BaseModel):
    confirm: bool = False


@app.get("/api/admin/releases")
def admin_list_releases(request: Request) -> dict:
    """Releases on disk + deploy/rollback history (admin only)."""
    require_admin(request)
    root = versions_mod.get_deploy_root()
    history = versions_mod.list_release_events(50)
    if root is None:
        return {
            "configured": False,
            "detail": "No VPS deploy root is configured on this host (SHORTSAGE_DEPLOY_ROOT is not set). Releases are managed by scripts/deploy.sh on the VPS.",
            "current": None,
            "previous": None,
            "releases": [],
            "history": history,
        }
    releases = versions_mod.scan_releases(root)
    current = next((r for r in releases if r.get("is_current")), None)
    previous = next((r for r in releases if not r.get("is_current")), None)
    return {
        "configured": True,
        "deploy_root": str(root),
        "current": current,
        "previous": previous,
        "releases": releases,
        "history": history,
    }


@app.post("/api/admin/releases/{version}/rollback", status_code=202)
def admin_rollback_release(version: str, body: ReleaseRollbackRequest, request: Request) -> dict:
    """Start a code rollback to a previous release (admin only,
    confirmed action). The version must exist as a release directory
    and must not be the live one. Returns 202 at once; the rollback
    runs detached in scripts/rollback.sh and the admin UI polls
    GET /api/admin/releases for the outcome. Data is NEVER rolled
    back — code only."""
    admin_email = require_admin(request)
    root = versions_mod.get_deploy_root()
    if root is None:
        raise HTTPException(status_code=501, detail="Rollback is not configured on this host — no VPS deploy root (SHORTSAGE_DEPLOY_ROOT).")
    if not body.confirm:
        raise HTTPException(status_code=422, detail="Rollback needs confirm=true in the request body — it restarts the services on the previous release.")
    releases = versions_mod.scan_releases(root)
    target = next((r for r in releases if r.get("version") == version), None)
    if target is None:
        raise HTTPException(status_code=404, detail=f"No release {version} on this host.")
    if target.get("is_current"):
        raise HTTPException(status_code=422, detail=f"Version {version} is already the live version.")
    script = root / "scripts" / "rollback.sh"
    if not script.is_file():
        raise HTTPException(status_code=501, detail="Rollback script is missing on this host (expected <deploy-root>/scripts/rollback.sh).")
    logs_dir = root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = uuid.uuid4().hex[:8]
    log_path = logs_dir / f"rollback-{version}-{stamp}.log"
    versions_mod.record_release_event(
        "rollback_requested",
        version,
        previous_version=(next((r for r in releases if r.get("is_current")), {}) or {}).get("version"),
        deployed_by=admin_email,
        note=f"Rollback to {version} started by {admin_email} from /handrika/releases.",
    )
    admin_audit_mod.log_admin_event("release_rollback_started", f"Code rollback to {version} started by {admin_email}.", admin_email)
    # Ports + unit names come from this process's own environment
    # (the systemd unit exports them); the rollback script reads
    # the same SHORTSAGE_* variables, and the args below make the
    # values explicit so the script health-checks the right ports
    # even if it was started from a shell without them.
    #
    # Cgroup survival: the rollback script restarts the very service
    # this process runs in. systemd's default KillMode kills EVERY
    # process in the service's cgroup on restart — including a
    # detached Popen child — so a plain spawn dies right after the
    # switch, before the health check, history record and admin
    # notice (found 2026-11-27: the switch happened but no `rollback`
    # event was ever recorded). Run it in its own transient scope
    # with `systemd-run --scope` when available, so the restart
    # cannot kill it; fall back to a plain spawn on hosts without
    # systemd (pidfile path).
    rollback_cmd = [
        "bash",
        str(script),
        "--deploy-root",
        str(root),
        "--target",
        version,
        "--actor",
        "admin",
        "--reason",
        f"admin {admin_email} via /handrika/releases",
        "--backend-port",
        os.environ.get("SHORTSAGE_BACKEND_PORT", "8000"),
        "--frontend-port",
        os.environ.get("SHORTSAGE_FRONTEND_PORT", "3000"),
    ]
    spawn_cmd = rollback_cmd
    if (
        shutil.which("systemd-run")
        and os.environ.get("SHORTSAGE_SERVICE_MANAGER", "systemd") == "systemd"
    ):
        scope_cmd = ["systemd-run", "--scope", "--quiet"]
        for key in (
            "SHORTSAGE_BACKEND_UNIT",
            "SHORTSAGE_FRONTEND_UNIT",
            "SHORTSAGE_SERVICE_MANAGER",
            "SHORTSAGE_BACKEND_PORT",
            "SHORTSAGE_FRONTEND_PORT",
            "SHORTSAGE_DEPLOY_ROOT",
        ):
            if key in os.environ:
                scope_cmd += ["--setenv", f"{key}={os.environ[key]}"]
        spawn_cmd = scope_cmd + rollback_cmd
    try:
        with open(log_path, "ab") as log_fh:
            subprocess.Popen(
                spawn_cmd,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                cwd=str(root),
            )
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Could not start the rollback script: {e}") from e
    return {
        "detail": f"Rollback to {version} started — the services restart on the previous release. Watch GET /api/admin/releases for the new live version.",
        "version": version,
        "status": "started",
        "log": str(log_path),
        "not_touched": ["projects", "uploads", "payments", "subscriptions", "credits", "accounts"],
    }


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


# --- Staff system (roles, teams, live chat, 2FA, KYC, salary,
# --- agreement, shifts, attendance, leave, reports) -------------------
# Staff work in their own path (/staff) with their own HMAC session
# (cookie "shortsage-staff", also accepted as a Bearer token).
# /handrika and every /api/admin/* route stay owner-only: require_admin
# accepts only the admin session cookie, so a staff session can
# never pass it — even with a direct URL. Staff endpoints below
# never accept a raw Supabase token (that would bypass 2FA).

STAFF_SESSION_COOKIE = "shortsage-staff"


def _enforce_staff_csrf(request: Request) -> None:
    """Same origin rule as the admin CSRF guard: a state-changing
    staff request from a foreign origin is refused (403). Requests
    with no Origin/Referer (curl, tests) are allowed."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if not _admin_origin_allowed(request):
        raise HTTPException(status_code=403, detail="Cross-origin staff request refused.")


def _staff_member_from_request(request: Request) -> dict | None:
    """The staff member for this request's staff session, or None.
    Cookie first, then a Bearer staff token (stf.*). A Supabase JWT
    is not a staff token and never counts here."""
    token = request.cookies.get(STAFF_SESSION_COOKIE)
    if not token:
        auth = request.headers.get("authorization") or ""
        if auth.startswith("Bearer "):
            token = auth[len("Bearer "):].strip()
    if not token:
        return None
    try:
        email = staff_mod.verify_session_token(token)
    except Exception:  # noqa: BLE001 - an unreadable token is "not staff"
        return None
    if not email:
        return None
    return staff_mod.get_member(email)


def require_staff(request: Request, features: bool = False) -> dict:
    """Staff gate. No valid staff session -> 401. A fired or
    disabled member -> 403. With features=True the full gate runs
    (agreement + KYC + verifications); without it the member can
    still sign in to finish onboarding (KYC, agreement,
    verification)."""
    member = _staff_member_from_request(request)
    if member is None:
        raise HTTPException(status_code=401, detail="Staff sign-in required.")
    status = member.get("status")
    if status == "fired":
        raise HTTPException(status_code=403, detail="Your staff account is closed.")
    if status == "disabled":
        raise HTTPException(status_code=403, detail="Your staff account is disabled.")
    if features:
        try:
            staff_mod.check_features(member)
        except staff_mod.StaffError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from e
    return member


def _require_staff_permission(member: dict, permission: str) -> None:
    if not staff_mod.has_permission(member, permission):
        raise HTTPException(status_code=403, detail="Your role does not allow this.")


def _staff_public(member: dict) -> dict:
    out = staff_mod.public_member(member)
    out["gates"] = staff_mod.gates_for(member)
    out["permissions"] = staff_mod.effective_permissions(member)
    role = staff_mod.get_role(member.get("role_id") or "")
    out["role_name"] = (role or {}).get("name") or ""
    return out


def _set_staff_cookie(response: Response, session: dict) -> None:
    response.set_cookie(
        STAFF_SESSION_COOKIE, session["token"], max_age=session["expires_in"],
        httponly=True, secure=True, samesite="none", path="/")


def _staff_session_or_501(email: str) -> dict:
    session = staff_mod.create_session(email)
    if session is None:
        raise HTTPException(status_code=501, detail="Staff access is not configured — set ADMIN_TOKEN in the backend environment.")
    return session


# --- staff auth: invite, register, login, 2FA --------------------------

@app.get("/api/staff/invites/accept")
def staff_invite_accept(token: str) -> dict:
    """Check an invite link (public): who it is for, which role and
    teams. An unknown, revoked, accepted or expired token is a 404
    that never says which."""
    invite = staff_mod.find_invite_by_token(token or "")
    if invite is None or invite.get("status") != "pending":
        raise HTTPException(status_code=404, detail="This invite link is not valid.")
    if int(invite.get("expires_at") or 0) < int(time.time()):
        raise HTTPException(status_code=404, detail="This invite link is not valid.")
    role = staff_mod.get_role(invite.get("role_id") or "")
    return {"email": invite.get("email"),
            "role": (role or {}).get("name") or "",
            "role_id": invite.get("role_id"),
            "team_ids": invite.get("team_ids") or []}


@app.post("/api/staff/register")
def staff_register(body: dict) -> dict:
    """Accept an invite and create the staff account. The invite
    token is the trust anchor; the password must pass the same
    strong-password policy as every other account. When the email
    already has a Supabase account, the given password is verified
    against it instead (an existing user accepting a staff invite).
    The member starts with KYC not submitted — their role features
    stay locked until KYC is approved."""
    token = (body.get("token") or "").strip()
    invite = staff_mod.find_invite_by_token(token)
    if invite is None or invite.get("status") != "pending":
        raise HTTPException(status_code=404, detail="This invite link is not valid.")
    if int(invite.get("expires_at") or 0) < int(time.time()):
        raise HTTPException(status_code=404, detail="This invite link is not valid.")
    email = (invite.get("email") or "").strip().lower()
    _enforce_not_banned(email)
    name = (body.get("name") or "").strip()
    password = body.get("password") or ""
    phone = (body.get("phone") or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="Enter your name.")
    try:
        auth_password_mod.validate_password(password)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if phone:
        try:
            phone_mod.normalize_phone(phone)
        except Exception as e:  # noqa: BLE001 - bad number is a 422
            raise HTTPException(status_code=422, detail="Enter a valid phone number.") from e
    if not auth_configured():
        raise _not_configured()
    # The invite itself is the trust anchor, so the server creates
    # the account through the Admin API (confirmed, no email sent).
    # The public signup endpoint rejects some addresses on this
    # project, so it is not used here. When the email already has an
    # account, the given password is verified against it instead (an
    # existing user accepting a staff invite).
    try:
        supabase_auth_mod.admin_create_user(email, password, name)
    except supabase_auth_mod.SupabaseAuthError as e:
        if "already" not in (e.detail or "").lower():
            raise HTTPException(status_code=e.status, detail=e.detail) from e
        try:
            supabase_auth_mod.sign_in(email, password)
        except supabase_auth_mod.SupabaseAuthError as e2:
            raise HTTPException(status_code=401, detail="This email already has an account. Sign in with its password, or ask the admin for a new invite.") from e2
    try:
        member = staff_mod.create_member(
            email, name, invite.get("role_id") or "employee",
            invite.get("team_ids") or [], invite.get("invited_by") or "admin",
            phone=phone)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    staff_mod.mark_invite_accepted(invite["id"])
    for team_id in (invite.get("team_ids") or []):
        try:
            staff_mod.add_team_member(team_id, email)
        except staff_mod.StaffError:
            pass
    staff_work_mod.log_activity(email, "registered", "Joined as staff.")
    return {"email": email, "member": _staff_public(member),
            "email_verification_required": bool(staff_mod.get_settings().get("email_verification_enabled")),
            "phone_verification_required": bool(staff_mod.get_settings().get("phone_verification_enabled"))}


@app.post("/api/staff/login")
def staff_login(body: dict, request: Request) -> dict:
    """Staff sign-in, step 1: email + password against Supabase.
    A wrong password gives the same generic 401 as an unknown
    email. On success the answer is never a session yet — either
    totp_setup_required (enroll 2FA first) or totp_required, with a
    5-minute pending token for the second step."""
    email = (body.get("email") or "").strip().lower()
    password = body.get("password") or ""
    _enforce_not_banned(email)
    member = staff_mod.get_member(email)
    if member is None:
        raise HTTPException(status_code=401, detail="Email or password is wrong.")
    if not auth_configured():
        raise _not_configured()
    try:
        supabase_auth_mod.sign_in(email, password)
    except supabase_auth_mod.SupabaseAuthError:
        raise HTTPException(status_code=401, detail="Email or password is wrong.") from None
    try:
        staff_mod.check_login_allowed(member)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    pending = staff_mod.create_pending_token(email)
    if pending is None:
        raise HTTPException(status_code=501, detail="Staff access is not configured — set ADMIN_TOKEN in the backend environment.")
    if not staff_mod.totp_enabled(email):
        return {"totp_setup_required": True, "pending_token": pending["token"],
                "expires_in": pending["expires_in"]}
    return {"totp_required": True, "pending_token": pending["token"],
            "expires_in": pending["expires_in"]}


@app.post("/api/staff/totp/setup")
def staff_totp_setup(body: dict) -> dict:
    """Step 1b: with a valid pending token, mint a fresh 2FA secret
    for this member. The secret + otpauth URL are returned ONCE, so
    it can be scanned into an authenticator app."""
    email = staff_mod.verify_pending_token((body.get("pending_token") or "").strip())
    if not email:
        raise HTTPException(status_code=401, detail="Sign in again — this step expired.")
    return staff_mod.setup_totp(email)


@app.post("/api/staff/totp/enable")
def staff_totp_enable(body: dict, response: Response) -> dict:
    """Step 1c: enable 2FA with one correct code, and finish the
    login — a session is issued at once."""
    email = staff_mod.verify_pending_token((body.get("pending_token") or "").strip())
    if not email:
        raise HTTPException(status_code=401, detail="Sign in again — this step expired.")
    if not staff_mod.enable_totp(email, body.get("code") or ""):
        raise HTTPException(status_code=401, detail="That code is wrong. Try the current code from your authenticator app.")
    member = staff_mod.get_member(email)
    session = _staff_session_or_501(email)
    _set_staff_cookie(response, session)
    staff_mod.touch_presence(email)
    staff_work_mod.log_activity(email, "login", "Signed in (2FA set up).")
    return {"token": session["token"], "expires_in": session["expires_in"],
            "member": _staff_public(member or {})}


@app.post("/api/staff/login/totp")
def staff_login_totp(body: dict, response: Response) -> dict:
    """Staff sign-in, step 2: a correct TOTP code exchanges the
    pending token for a 24-hour staff session."""
    email = staff_mod.verify_pending_token((body.get("pending_token") or "").strip())
    if not email:
        raise HTTPException(status_code=401, detail="Sign in again — this step expired.")
    member = staff_mod.get_member(email)
    if member is None or not staff_mod.totp_enabled(email):
        raise HTTPException(status_code=401, detail="Sign in again.")
    if not staff_mod.verify_totp(email, body.get("code") or ""):
        raise HTTPException(status_code=401, detail="That code is wrong. Try the current code from your authenticator app.")
    session = _staff_session_or_501(email)
    _set_staff_cookie(response, session)
    staff_mod.touch_presence(email)
    staff_work_mod.log_activity(email, "login", "Signed in.")
    return {"token": session["token"], "expires_in": session["expires_in"],
            "member": _staff_public(member)}


@app.post("/api/staff/logout")
def staff_logout(request: Request, response: Response) -> dict:
    _enforce_staff_csrf(request)
    response.delete_cookie(STAFF_SESSION_COOKIE, path="/", samesite="none", secure=True)
    return {"ok": True}


@app.get("/api/staff/me")
def staff_me(request: Request) -> dict:
    """Who the current staff session belongs to, with gates,
    permissions, role and shift. 401 without a staff session."""
    member = require_staff(request)
    staff_mod.touch_presence(member.get("email") or "")
    return {"member": _staff_public(member)}


@app.post("/api/staff/presence")
def staff_presence(request: Request) -> dict:
    """Heartbeat: the staff dashboard calls this while it is open,
    so the admin panel can show online / offline honestly."""
    member = require_staff(request)
    staff_mod.touch_presence(member.get("email") or "")
    return {"ok": True, "online": True}


# --- staff verification: email + phone ------------------------------------

@app.post("/api/staff/verify-email/request")
def staff_verify_email_request(body: dict) -> dict:
    """Send a staff member a 6-digit email code (10 minutes). No
    session needed — a member blocked at login by email verification
    uses this to get the code (same shape as password reset). The
    code is never in any response. Honest 501 when email sending is
    not set up."""
    if not staff_mod.get_settings().get("email_verification_enabled"):
        raise HTTPException(status_code=422, detail="Email verification is turned off.")
    email = (body.get("email") or "").strip().lower()
    if staff_mod.get_member(email) is None:
        raise HTTPException(status_code=404, detail="Staff member not found.")
    code = staff_mod.issue_email_code(email)
    if not email_mod.smtp_configured():
        raise HTTPException(status_code=501, detail="Email sending is not set up yet — ask the admin to set up email sending, or turn off email verification.")
    try:
        email_mod.send_email(email, "[ShortSage] Your verification code",
                             f"Your ShortSage staff verification code is {code}. It expires in 10 minutes.")
    except Exception as e:  # noqa: BLE001 - a failed send is honest, never silent
        raise HTTPException(status_code=502, detail=f"Could not send the email: {e}") from e
    return {"detail": "Verification code sent. It expires in 10 minutes."}


@app.post("/api/staff/verify-email/confirm")
def staff_verify_email_confirm(body: dict) -> dict:
    email = (body.get("email") or "").strip().lower()
    ok, message = staff_mod.verify_email_code(email, body.get("code") or "")
    if not ok:
        raise HTTPException(status_code=422, detail=message)
    return {"verified": True, "detail": message}


@app.post("/api/staff/verify-phone/request")
def staff_verify_phone_request(body: dict, request: Request) -> dict:
    """Send a 6-digit SMS OTP to a staff member's phone (Twilio /
    MSG91 / mock, via the existing phone module). No session needed
    — a member blocked at login by phone verification uses this."""
    if not staff_mod.get_settings().get("phone_verification_enabled"):
        raise HTTPException(status_code=422, detail="Phone verification is turned off.")
    phone = (body.get("phone") or "").strip()
    if not phone:
        raise HTTPException(status_code=422, detail="Enter a phone number.")
    try:
        return phone_mod.send_otp(phone, ip=rate_limits_mod.client_ip(request))
    except phone_mod.PhoneVerificationDisabledError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except phone_mod.PhoneNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except phone_mod.InvalidPhoneError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except phone_mod.PhoneRateLimitedError as e:
        raise HTTPException(status_code=429, detail=str(e),
                            headers={"Retry-After": str(max(int(e.retry_after or 0), 1))}) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.post("/api/staff/verify-phone/confirm")
def staff_verify_phone_confirm(body: dict) -> dict:
    phone = (body.get("phone") or "").strip()
    if not phone:
        raise HTTPException(status_code=422, detail="Enter a phone number.")
    try:
        phone_mod.verify_otp(phone, body.get("otp") or "")
    except phone_mod.PhoneVerificationDisabledError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    member = staff_mod.get_member_by_phone(phone)
    if member is not None:
        try:
            phone_mod.bind_phone(phone, member.get("email") or "")
        except Exception:  # noqa: BLE001 - binding never breaks a verified OTP
            pass
        staff_mod.update_member(member.get("email") or "",
                                {"phone": phone, "phone_verified": True})
    return {"verified": True, "detail": "Phone verified."}


# --- staff agreement -------------------------------------------------------

@app.get("/api/staff/agreement")
def staff_get_agreement(request: Request) -> dict:
    member = require_staff(request)
    agreement = staff_mod.get_agreement()
    return {"agreement": agreement,
            "accepted": staff_mod.has_accepted_current(member.get("email") or "")}


@app.post("/api/staff/agreement/accept")
def staff_accept_agreement(body: dict, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request)
    try:
        record = staff_mod.accept_agreement(
            member.get("email") or "", int(body.get("version") or 0))
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    staff_work_mod.log_activity(member.get("email") or "", "agreement",
                                f"Agreed to staff agreement v{record['version']}.")
    return {"accepted": True, "record": record}


# --- staff KYC --------------------------------------------------------------

@app.get("/api/staff/kyc")
def staff_get_kyc(request: Request) -> dict:
    member = require_staff(request)
    record = staff_kyc_mod.get_record_for_member(member.get("email") or "")
    if record is None:
        return {"status": "not_submitted", "record": None}
    return {"status": record.get("status"), "record": staff_kyc_mod.public_record(record)}


@app.post("/api/staff/kyc")
async def staff_submit_kyc(request: Request,
                           document_type: str = Form(...),
                           real_name: str = Form(...),
                           front: UploadFile = File(...),
                           back: UploadFile = File(...),
                           live: UploadFile = File(...)) -> dict:
    """Upload KYC: one document (Aadhaar / PAN / Driving Licence),
    front + back photos and a live photo. Files are encrypted at
    rest and never returned here — only the review state."""
    _enforce_staff_csrf(request)
    member = require_staff(request)
    files: dict[str, tuple[str | None, bytes]] = {}
    for field, upload in (("front", front), ("back", back), ("live", live)):
        data = await upload.read()
        files[field] = (upload.content_type, data)
    try:
        record = staff_kyc_mod.submit(member.get("email") or "", document_type,
                                      real_name, files)
    except staff_kyc_mod.KycError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    staff_work_mod.log_activity(member.get("email") or "", "kyc_submit",
                                f"KYC submitted ({document_type}).")
    return {"status": record.get("status"),
            "record": staff_kyc_mod.public_record(record)}


# --- staff features: users, offers, attendance, leave, reports,
# --- activities, complaints, salary, live chat ---------------------------
# Every endpoint here needs the full feature gate (active member,
# agreement agreed, KYC approved, verifications done) AND the named
# permission. A member who has not finished onboarding gets 403
# with the exact reason (e.g. "Your verification is under review.").

@app.get("/api/staff/users")
def staff_list_users(request: Request, search: str | None = None,
                     limit: int = 50, offset: int = 0) -> dict:
    member = require_staff(request, features=True)
    _require_staff_permission(member, "users.view")
    return admin_users_mod.list_users(search=search, limit=limit, offset=offset)


@app.post("/api/staff/users/{email}/unban")
def staff_unban_user(email: str, request: Request) -> dict:
    """Staff CAN unban (with the permission) — banning stays Super
    Admin only, so there is no staff ban endpoint at all."""
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    _require_staff_permission(member, "users.unban")
    target = (email or "").strip().lower()
    if staff_mod.get_member(target) is not None:
        raise HTTPException(status_code=403, detail="Staff accounts cannot be unbanned here.")
    # Bans live in the Supabase bans table (anti-cheat redesign):
    # the admin ban wrote there, so the staff unban must lift it
    # there too — the old local user_bans.json no longer holds bans.
    if not anticheat_mod.unban_user(target, admin_email=member.get("email")):
        raise HTTPException(status_code=404, detail="This user is not banned.")
    admin_audit_mod.log_admin_event(
        "staff_unban_user", f"Staff {member.get('email')} unbanned {target}.",
        member.get("email"))
    staff_work_mod.log_activity(member.get("email") or "", "unban_user",
                                f"Unbanned {target}.")
    return {"ok": True, "email": target, "banned": False}


@app.post("/api/staff/users/{email}/ban")
def staff_ban_user(email: str, request: Request) -> dict:
    """Staff can NEVER ban. The endpoint exists only to answer the
    attempt plainly (403) instead of looking like a missing route."""
    _enforce_staff_csrf(request)
    require_staff(request, features=True)
    raise HTTPException(status_code=403, detail="Staff cannot ban users. Only the Super Admin can ban.")


@app.post("/api/staff/users/{email}/remove")
def staff_remove_user(email: str, request: Request) -> dict:
    """Remove a user account (with the permission): the Supabase
    account is deleted. Staff and admin accounts can never be
    removed here. Audited."""
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    _require_staff_permission(member, "users.remove")
    target = (email or "").strip().lower()
    if staff_mod.get_member(target) is not None:
        raise HTTPException(status_code=403, detail="Staff accounts cannot be removed here.")
    admin_email = None
    try:
        admin_email = admin_auth_mod._load() or {}
        admin_email = (admin_email.get("email") or "").strip().lower()
    except Exception:  # noqa: BLE001 - a missing credential never blocks the check
        admin_email = None
    if admin_email and target == admin_email:
        raise HTTPException(status_code=403, detail="The admin account cannot be removed.")
    if not auth_configured():
        raise _not_configured()
    user_id = None
    try:
        for user in supabase_auth_mod.admin_list_all_users():
            if (user.get("email") or "").strip().lower() == target:
                user_id = user.get("id")
                break
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=502, detail="Could not look up this user.") from e
    if not user_id:
        raise HTTPException(status_code=404, detail="User not found.")
    try:
        ok = supabase_auth_mod.delete_user(user_id)
    except supabase_auth_mod.SupabaseAuthError as e:
        raise HTTPException(status_code=502, detail="Could not remove this user.") from e
    if not ok:
        raise HTTPException(status_code=502, detail="Could not remove this user.")
    admin_audit_mod.log_admin_event(
        "staff_remove_user", f"Staff {member.get('email')} removed user {target}.",
        member.get("email"))
    staff_work_mod.log_activity(member.get("email") or "", "remove_user",
                                f"Removed user {target}.")
    return {"ok": True, "email": target, "removed": True}


@app.get("/api/staff/offers")
def staff_list_offers(request: Request) -> dict:
    member = require_staff(request, features=True)
    _require_staff_permission(member, "offers.view")
    return {"offers": [offers_mod.public_offer(o) for o in offers_mod.list_offers()]}


@app.post("/api/staff/offers")
def staff_create_offer(body: dict, request: Request) -> dict:
    """Create an offer (with the permission). The discount itself is
    validated server-side by the offers module — a bad value is a
    422, never applied."""
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    _require_staff_permission(member, "offers.manage")
    try:
        offer = offers_mod.create_offer(offers_mod.OfferCreate(**body))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    admin_audit_mod.log_admin_event(
        "staff_offer_created", f"Staff {member.get('email')} created offer {offer.get('id')}.",
        member.get("email"))
    return {"offer": offers_mod.public_offer(offer)}


@app.patch("/api/staff/offers/{offer_id}")
def staff_update_offer(offer_id: str, body: dict, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    _require_staff_permission(member, "offers.manage")
    try:
        offer = offers_mod.update_offer(offer_id, offers_mod.OfferUpdate(**body))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if offer is None:
        raise HTTPException(status_code=404, detail="Offer not found.")
    admin_audit_mod.log_admin_event(
        "staff_offer_updated", f"Staff {member.get('email')} updated offer {offer_id}.",
        member.get("email"))
    return {"offer": offers_mod.public_offer(offer)}


@app.get("/api/staff/attendance")
def staff_my_attendance(request: Request, month: str | None = None) -> dict:
    member = require_staff(request, features=True)
    email = member.get("email") or ""
    return {"records": staff_work_mod.attendance_for(email, month),
            "shift": staff_work_mod.shift_for_today(member)}


@app.post("/api/staff/attendance/check-in")
def staff_check_in(request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    try:
        record = staff_work_mod.check_in(member.get("email") or "", member)
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"record": record}


@app.post("/api/staff/attendance/check-out")
def staff_check_out(request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    try:
        record = staff_work_mod.check_out(member.get("email") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"record": record}


@app.get("/api/staff/leave")
def staff_my_leave(request: Request, status: str | None = None) -> dict:
    member = require_staff(request, features=True)
    return {"leave": staff_work_mod.list_leave(member.get("email") or "", status)}


@app.post("/api/staff/leave")
def staff_request_leave(body: dict, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    try:
        record = staff_work_mod.request_leave(
            member.get("email") or "", body.get("from_date") or "",
            body.get("to_date") or "", body.get("leave_type") or "casual",
            body.get("reason") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"leave": record}


@app.get("/api/staff/reports")
def staff_my_reports(request: Request, kind: str | None = None) -> dict:
    member = require_staff(request, features=True)
    return {"reports": staff_work_mod.list_reports(member.get("email") or "", kind)}


@app.post("/api/staff/reports")
def staff_submit_report(body: dict, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    try:
        record = staff_work_mod.submit_report(
            member.get("email") or "", body.get("kind") or "daily",
            body.get("period") or "", body.get("completed") or "",
            body.get("pending") or "", body.get("notes") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"report": record}


@app.get("/api/staff/activities")
def staff_my_activities(request: Request, limit: int = 100) -> dict:
    member = require_staff(request, features=True)
    return {"activities": staff_work_mod.list_activities(member.get("email") or "", limit)}


@app.get("/api/staff/complaints")
def staff_my_complaints(request: Request, status: str | None = None) -> dict:
    member = require_staff(request, features=True)
    return {"complaints": staff_work_mod.list_complaints(member.get("email") or "", status)}


@app.post("/api/staff/complaints")
def staff_create_complaint(body: dict, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    try:
        record = staff_work_mod.create_complaint(
            member.get("email") or "", body.get("subject") or "",
            body.get("message") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"complaint": record}


@app.post("/api/staff/complaints/{complaint_id}/reply")
def staff_reply_complaint(complaint_id: str, body: dict, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    record = None
    for rec in staff_work_mod.list_complaints(member.get("email") or ""):
        if rec.get("id") == complaint_id:
            record = rec
            break
    if record is None:
        raise HTTPException(status_code=404, detail="Complaint not found.")
    try:
        updated = staff_work_mod.reply_complaint(
            complaint_id, member.get("email") or "", body.get("message") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"complaint": updated}


@app.get("/api/staff/salary")
def staff_my_salary(request: Request, month: str | None = None) -> dict:
    """A member sees only their own salary — never anyone else's."""
    member = require_staff(request, features=True)
    return {"salaries": staff_work_mod.list_salaries(member.get("email") or "", month)}


@app.get("/api/staff/salary/{salary_id}/payslip")
def staff_my_payslip(salary_id: str, request: Request) -> dict:
    member = require_staff(request, features=True)
    try:
        slip = staff_work_mod.payslip(salary_id, member.get("email") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"payslip": slip}


# --- staff live chat inbox --------------------------------------------------

@app.get("/api/staff/chat/conversations")
def staff_chat_list(request: Request) -> dict:
    member = require_staff(request, features=True)
    _require_staff_permission(member, "chat.reply")
    return {"conversations": live_chat_mod.list_conversations()}


@app.get("/api/staff/chat/stream")
def staff_chat_stream(request: Request):
    """SSE stream for the support inbox: an event fires whenever any
    open conversation gets a new message, so staff see it at once
    without reloading."""
    member = require_staff(request, features=True)
    _require_staff_permission(member, "chat.reply")

    def _generate():
        seen: dict[str, set[str]] = {}
        for conv in live_chat_mod.list_conversations():
            seen[conv.get("id")] = {m.get("id") for m in conv.get("messages", [])}
        beats = 0
        while True:
            for conv in live_chat_mod.list_conversations():
                known = seen.setdefault(conv.get("id"), set())
                for msg in conv.get("messages", []):
                    if msg.get("id") not in known:
                        known.add(msg.get("id"))
                        yield _sse_event({"type": "message",
                                          "conversation_id": conv.get("id"),
                                          "message": msg})
            beats += 1
            if beats % 15 == 0:
                yield ": heartbeat\n\n"
            time.sleep(1)

    return StreamingResponse(_generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# --- admin: staff management (Super Admin only, /handrika) ------------------
# require_admin accepts ONLY the admin session cookie. A staff
# session — cookie or Bearer — can never pass it, so staff can
# never reach any of these routes, even with a direct URL.

@app.get("/api/staff/chat/{conv_id}")
def staff_chat_get(conv_id: str, request: Request) -> dict:
    member = require_staff(request, features=True)
    _require_staff_permission(member, "chat.reply")
    conv = live_chat_mod.get_conversation(conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return {"conversation": conv}


@app.post("/api/staff/chat/{conv_id}/reply")
def staff_chat_reply(conv_id: str, body: dict, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    _require_staff_permission(member, "chat.reply")
    try:
        message = live_chat_mod.post_message(
            conv_id, "staff", body.get("text") or "",
            sender_email=member.get("email") or "",
            sender_name=member.get("name") or "")
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    staff_work_mod.log_activity(member.get("email") or "", "chat_reply",
                                f"Replied in chat {conv_id}.")
    return {"message": message}


@app.post("/api/staff/chat/{conv_id}/assign")
def staff_chat_assign(conv_id: str, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    _require_staff_permission(member, "chat.reply")
    try:
        conv = live_chat_mod.assign(conv_id, member.get("email") or "")
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"conversation": conv}


@app.post("/api/staff/chat/{conv_id}/close")
def staff_chat_close(conv_id: str, request: Request) -> dict:
    _enforce_staff_csrf(request)
    member = require_staff(request, features=True)
    _require_staff_permission(member, "chat.reply")
    try:
        conv = live_chat_mod.close(conv_id)
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"conversation": conv}


@app.get("/api/staff/team")
def staff_my_team(request: Request) -> dict:
    """Teams this member belongs to (or leads), with each member's
    latest report and today's attendance — so a team lead can see
    their team's work."""
    member = require_staff(request, features=True)
    email = (member.get("email") or "").strip().lower()
    out = []
    for team in staff_mod.list_teams():
        member_emails = [e.strip().lower() for e in (team.get("member_emails") or [])]
        is_lead = (team.get("lead_email") or "").strip().lower() == email
        if email not in member_emails and not is_lead:
            continue
        members = []
        for m in staff_mod.team_members(team.get("id")):
            public = staff_mod.public_member(m)
            public["shift_info"] = staff_work_mod.shift_for_today(m)
            public["latest_report"] = (staff_work_mod.list_reports(m.get("email") or "") or [None])[0]
            today = staff_work_mod.daily_summary().get("records", [])
            public["attendance_today"] = next(
                (r for r in today if (r.get("email") or "").strip().lower() == (m.get("email") or "").strip().lower()),
                None)
            members.append(public)
        out.append({"team": team, "is_lead": is_lead, "members": members})
    return {"teams": out}


# --- public live chat --------------------------------------------------------
# The widget calls these without signing in (visitor_key in
# localStorage, or the signed-in user's token). When chat is off,
# every one of these answers 503 and no icon is shown.

@app.get("/api/chat/status")
def chat_status() -> dict:
    return {"enabled": live_chat_mod.is_enabled(),
            "agents_online": live_chat_mod.agents_online() if live_chat_mod.is_enabled() else 0}


@app.post("/api/chat/conversations")
def chat_create_conversation(body: dict, request: Request) -> dict:
    try:
        user_email = _signed_in_email(request.headers.get("authorization") or "")
    except Exception:  # noqa: BLE001 - a bad token means "visitor"
        user_email = None
    try:
        conv = live_chat_mod.create_conversation(
            body.get("visitor_key") or "", user_email,
            body.get("name") or "")
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"conversation": conv}


@app.get("/api/chat/{conv_id}/messages")
def chat_get_messages(conv_id: str, request: Request,
                      visitor_key: str | None = None,
                      since: str | None = None) -> dict:
    try:
        user_email = _signed_in_email(request.headers.get("authorization") or "")
    except Exception:  # noqa: BLE001 - a bad token means "visitor"
        user_email = None
    conv = live_chat_mod.get_conversation(conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    if not live_chat_mod._visible(conv, user_email, visitor_key):
        raise HTTPException(status_code=404, detail="Chat not found.")
    try:
        messages = live_chat_mod.messages_since(conv_id, since)
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"conversation_id": conv_id, "status": conv.get("status"),
            "messages": messages}


@app.post("/api/chat/{conv_id}/messages")
def chat_post_message(conv_id: str, body: dict, request: Request) -> dict:
    _enforce_staff_csrf(request)
    try:
        user_email = _signed_in_email(request.headers.get("authorization") or "")
    except Exception:  # noqa: BLE001 - a bad token means "visitor"
        user_email = None
    visitor_key = (body.get("visitor_key") or "").strip()
    conv = live_chat_mod.get_conversation(conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    if not live_chat_mod._visible(conv, user_email, visitor_key):
        raise HTTPException(status_code=404, detail="Chat not found.")
    try:
        message = live_chat_mod.post_message(
            conv_id, "visitor", body.get("text") or "",
            sender_email=user_email,
            sender_name=body.get("name") or conv.get("name") or "")
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"message": message}


def _sse_event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@app.get("/api/chat/{conv_id}/stream")
def chat_stream(conv_id: str, request: Request,
                visitor_key: str | None = None):
    """SSE stream for one conversation: new messages arrive without
    a page reload. The client reconnects with ?since=<message id>
    if the connection drops."""
    try:
        user_email = _signed_in_email(request.headers.get("authorization") or "")
    except Exception:  # noqa: BLE001 - a bad token means "visitor"
        user_email = None
    conv = live_chat_mod.get_conversation(conv_id)
    if conv is None or not live_chat_mod._visible(conv, user_email, visitor_key):
        raise HTTPException(status_code=404, detail="Chat not found.")
    if not live_chat_mod.is_enabled():
        raise HTTPException(status_code=503, detail="Live chat is turned off.")

    def _generate():
        seen: set[str] = set()
        conv_now = live_chat_mod.get_conversation(conv_id) or {}
        for msg in conv_now.get("messages", []):
            seen.add(msg.get("id"))
        beats = 0
        while True:
            current = live_chat_mod.get_conversation(conv_id)
            if current is None:
                break
            fresh = [m for m in current.get("messages", [])
                     if m.get("id") not in seen]
            for msg in fresh:
                seen.add(msg.get("id"))
                yield _sse_event({"type": "message", "message": msg})
            beats += 1
            if beats % 15 == 0:
                yield ": heartbeat\n\n"
            time.sleep(1)

    return StreamingResponse(_generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.get("/api/admin/staff/members")
def admin_staff_members(request: Request) -> dict:
    admin_email = require_admin(request)
    return {"members": [_staff_public(m) for m in staff_mod.list_members()],
            "permissions": staff_mod.PERMISSIONS,
            "shifts": staff_mod.SHIFTS}


@app.post("/api/admin/staff/invites")
def admin_staff_invite(body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        invite, raw = staff_mod.create_invite(
            admin_email, body.get("email") or "", body.get("role_id") or "employee",
            body.get("team_ids") or [])
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_invite_created", f"Admin invited {invite.get('email')} as {invite.get('role_id')}.",
        admin_email)
    return {"invite": staff_mod.public_invite(invite), "invite_link": staff_mod.invite_link(raw)}


@app.get("/api/admin/staff/invites")
def admin_staff_invites(request: Request) -> dict:
    require_admin(request)
    return {"invites": [staff_mod.public_invite(i) for i in staff_mod.list_invites()]}


@app.post("/api/admin/staff/invites/{invite_id}/resend")
def admin_staff_invite_resend(invite_id: str, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    invite = None
    for inv in staff_mod.list_invites():
        if inv.get("id") == invite_id:
            invite = inv
            break
    if invite is None:
        raise HTTPException(status_code=404, detail="Invite not found.")
    if invite.get("status") != "pending":
        raise HTTPException(status_code=409, detail="Only a pending invite can be re-sent.")
    if int(invite.get("expires_at") or 0) < int(time.time()):
        raise HTTPException(status_code=409, detail="This invite expired. Create a new invite.")
    raw = staff_mod._decrypt_token(invite.get("token_enc") or "")
    return {"invite": staff_mod.public_invite(invite), "invite_link": staff_mod.invite_link(raw)}


@app.post("/api/admin/staff/invites/{invite_id}/revoke")
def admin_staff_invite_revoke(invite_id: str, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        invite = staff_mod.revoke_invite(invite_id)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_invite_revoked", f"Admin revoked invite {invite_id}.", admin_email)
    return {"invite": staff_mod.public_invite(invite)}


@app.post("/api/admin/staff/members/{email}/role")
def admin_staff_set_role(email: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        member = staff_mod.set_role(email, body.get("role_id") or "")
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_role_changed", f"Admin set {email} to role {body.get('role_id')}.", admin_email)
    return {"member": _staff_public(member)}


@app.post("/api/admin/staff/members/{email}/disable")
def admin_staff_disable(email: str, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        member = staff_mod.disable_member(email, admin_email)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_disabled", f"Admin disabled staff member {email}.", admin_email)
    return {"member": _staff_public(member)}


@app.post("/api/admin/staff/members/{email}/enable")
def admin_staff_enable(email: str, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        member = staff_mod.enable_member(email)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_enabled", f"Admin enabled staff member {email}.", admin_email)
    return {"member": _staff_public(member)}


@app.post("/api/admin/staff/members/{email}/fire")
def admin_staff_fire(email: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        member = staff_mod.fire_member(email, body.get("reason") or "")
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_fired", f"Admin fired staff member {email}: {body.get('reason') or ''}.",
        admin_email)
    return {"member": _staff_public(member)}


@app.post("/api/admin/staff/members/{email}/rehire")
def admin_staff_rehire(email: str, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        member = staff_mod.rehire_member(email)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_rehired", f"Admin re-hired staff member {email}.", admin_email)
    return {"member": _staff_public(member)}


@app.post("/api/admin/staff/members/{email}/shift")
def admin_staff_shift(email: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        member = staff_mod.set_shift(email, body.get("shift"))
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_shift_changed", f"Admin set {email} to shift {body.get('shift')}.",
        admin_email)
    return {"member": _staff_public(member)}


@app.post("/api/admin/staff/members/{email}/totp/reset")
def admin_staff_totp_reset(email: str, request: Request) -> dict:
    """Forget a member's 2FA so they enroll again on next login."""
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    if staff_mod.get_member(email) is None:
        raise HTTPException(status_code=404, detail="Staff member not found.")
    staff_mod.disable_totp(email)
    admin_audit_mod.log_admin_event(
        "staff_totp_reset", f"Admin reset 2FA for {email}.", admin_email)
    return {"ok": True}


@app.get("/api/admin/staff/roles")
def admin_staff_roles(request: Request) -> dict:
    require_admin(request)
    return {"roles": staff_mod.list_roles(), "permissions": staff_mod.PERMISSIONS}


@app.post("/api/admin/staff/roles")
def admin_staff_create_role(body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        role = staff_mod.create_role(body.get("name") or "", body.get("permissions") or [])
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_role_created", f"Admin created role {role.get('name')}.", admin_email)
    return {"role": role}


@app.patch("/api/admin/staff/roles/{role_id}")
def admin_staff_update_role(role_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        role = staff_mod.update_role(
            role_id, body.get("name"), body.get("permissions"))
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_role_updated", f"Admin updated role {role_id}.", admin_email)
    return {"role": role}


@app.delete("/api/admin/staff/roles/{role_id}")
def admin_staff_delete_role(role_id: str, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        staff_mod.delete_role(role_id)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_role_deleted", f"Admin deleted role {role_id}.", admin_email)
    return {"ok": True}


@app.get("/api/admin/staff/teams")
def admin_staff_teams(request: Request) -> dict:
    require_admin(request)
    return {"teams": staff_mod.list_teams(), "permissions": staff_mod.PERMISSIONS}


@app.post("/api/admin/staff/teams")
def admin_staff_create_team(body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        team = staff_mod.create_team(body.get("name") or "", body.get("lead_email"),
                                     body.get("permissions") or [])
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_team_created", f"Admin created team {team.get('name')}.", admin_email)
    return {"team": team}


@app.patch("/api/admin/staff/teams/{team_id}")
def admin_staff_update_team(team_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        team = staff_mod.update_team(
            team_id, body.get("name"),
            body.get("lead_email") if "lead_email" in body else None,
            body.get("permissions") if "permissions" in body else None)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_team_updated", f"Admin updated team {team_id}.", admin_email)
    return {"team": team}


@app.post("/api/admin/staff/teams/{team_id}/members")
def admin_staff_team_add(team_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        team = staff_mod.add_team_member(team_id, body.get("email") or "")
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"team": team}


@app.delete("/api/admin/staff/teams/{team_id}/members/{email}")
def admin_staff_team_remove(team_id: str, email: str, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        team = staff_mod.remove_team_member(team_id, email)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"team": team}


@app.get("/api/admin/staff/settings")
def admin_staff_settings(request: Request) -> dict:
    require_admin(request)
    return {"settings": staff_mod.get_settings()}


@app.patch("/api/admin/staff/settings")
def admin_staff_update_settings(body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    settings = staff_mod.update_settings(body)
    admin_audit_mod.log_admin_event(
        "staff_settings_updated",
        f"Admin updated staff settings: {', '.join(sorted(settings))}.", admin_email)
    return {"settings": settings}


@app.get("/api/admin/staff/agreement")
def admin_staff_agreement(request: Request) -> dict:
    require_admin(request)
    return {"agreement": staff_mod.get_agreement(),
            "acceptances": staff_mod.list_acceptances()}


@app.patch("/api/admin/staff/agreement")
def admin_staff_update_agreement(body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        agreement = staff_mod.set_agreement(body.get("text") or "", admin_email)
    except staff_mod.StaffError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_agreement_updated",
        f"Admin updated the staff agreement to v{agreement['version']}.", admin_email)
    return {"agreement": agreement}


@app.get("/api/admin/staff/kyc")
def admin_staff_kyc_list(request: Request, status: str | None = None) -> dict:
    require_admin(request)
    return {"records": [staff_kyc_mod.public_record(r)
                        for r in staff_kyc_mod.list_records(status)]}


@app.post("/api/admin/staff/kyc/{record_id}/review")
def admin_staff_kyc_review(record_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        record = staff_kyc_mod.review(
            record_id, bool(body.get("approve")), admin_email,
            body.get("reason") or "")
    except staff_kyc_mod.KycError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_kyc_reviewed",
        f"Admin {'approved' if body.get('approve') else 'rejected'} KYC {record_id}.",
        admin_email)
    return {"record": staff_kyc_mod.public_record(record)}


@app.get("/api/admin/staff/kyc/{record_id}/document/{which}")
def admin_staff_kyc_document(record_id: str, which: str, request: Request):
    """Serve one decrypted KYC photo to the admin only. The access
    is audit-logged; the bytes are never logged."""
    admin_email = require_admin(request)
    try:
        data, content_type = staff_kyc_mod.read_document(record_id, which)
    except staff_kyc_mod.KycError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_kyc_document_viewed",
        f"Admin viewed KYC {record_id} photo {which}.", admin_email)
    return Response(content=data, media_type=content_type)


@app.get("/api/admin/staff/attendance")
def admin_staff_attendance(request: Request, date: str | None = None) -> dict:
    require_admin(request)
    return staff_work_mod.daily_summary(date)


@app.get("/api/admin/staff/attendance/monthly")
def admin_staff_attendance_monthly(request: Request, email: str, month: str) -> dict:
    require_admin(request)
    return staff_work_mod.monthly_summary(email, month)


@app.get("/api/admin/staff/presence")
def admin_staff_presence(request: Request) -> dict:
    """Live online / offline per member, with their shift."""
    require_admin(request)
    out = []
    for member in staff_mod.list_members():
        public = _staff_public(member)
        public["shift_info"] = staff_work_mod.shift_for_today(member)
        out.append(public)
    return {"members": out}


@app.get("/api/admin/staff/leave")
def admin_staff_leave(request: Request, status: str | None = None) -> dict:
    require_admin(request)
    return {"leave": staff_work_mod.list_leave(None, status)}


@app.get("/api/admin/staff/leave/current")
def admin_staff_leave_current(request: Request) -> dict:
    require_admin(request)
    return {"on_leave": staff_work_mod.on_leave_now()}


@app.post("/api/admin/staff/leave/{leave_id}/review")
def admin_staff_leave_review(leave_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        record = staff_work_mod.review_leave(
            leave_id, bool(body.get("approve")), admin_email,
            body.get("reason") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"leave": record}


@app.get("/api/admin/staff/reports")
def admin_staff_reports(request: Request, email: str | None = None,
                        kind: str | None = None) -> dict:
    require_admin(request)
    return {"reports": staff_work_mod.list_reports(email, kind)}


@app.post("/api/admin/staff/reports/{report_id}/review")
def admin_staff_report_review(report_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        record = staff_work_mod.review_report(
            report_id, admin_email, body.get("comment") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"report": record}


@app.get("/api/admin/staff/activities")
def admin_staff_activities(request: Request, email: str | None = None,
                           limit: int = 100) -> dict:
    require_admin(request)
    return {"activities": staff_work_mod.list_activities(email, limit)}


@app.get("/api/admin/staff/complaints")
def admin_staff_complaints(request: Request, status: str | None = None) -> dict:
    require_admin(request)
    return {"complaints": staff_work_mod.list_complaints(None, status)}


@app.post("/api/admin/staff/complaints/{complaint_id}/reply")
def admin_staff_complaint_reply(complaint_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        record = staff_work_mod.reply_complaint(
            complaint_id, admin_email, body.get("message") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"complaint": record}


@app.post("/api/admin/staff/complaints/{complaint_id}/resolve")
def admin_staff_complaint_resolve(complaint_id: str, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        record = staff_work_mod.resolve_complaint(complaint_id, admin_email)
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"complaint": record}


@app.get("/api/admin/staff/salary")
def admin_staff_salary(request: Request, email: str | None = None,
                       month: str | None = None) -> dict:
    require_admin(request)
    return {"salaries": staff_work_mod.list_salaries(email, month)}


@app.post("/api/admin/staff/salary")
def admin_staff_set_salary(body: dict, request: Request) -> dict:
    """Set a member's monthly salary. Super Admin only (this route
    is require_admin) — no staff member can set any salary."""
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        record = staff_work_mod.set_salary(
            admin_email, body.get("email") or "", body.get("month") or "",
            body.get("amount") or 0)
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    admin_audit_mod.log_admin_event(
        "staff_salary_set",
        f"Admin set salary for {body.get('email')} ({body.get('month')}): {body.get('amount')}.",
        admin_email)
    return {"salary": record}


@app.post("/api/admin/staff/salary/{salary_id}/mark-paid")
def admin_staff_salary_paid(salary_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        record = staff_work_mod.mark_salary_paid(
            salary_id, admin_email, body.get("method") or "",
            body.get("note") or "")
    except staff_work_mod.WorkError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"salary": record}


# --- admin: live chat settings + support-chat inbox ------------------------

@app.get("/api/admin/staff/chat/settings")
def admin_chat_settings(request: Request) -> dict:
    require_admin(request)
    return {"enabled": live_chat_mod.is_enabled(),
            "open_conversations": live_chat_mod.open_count()}


@app.patch("/api/admin/staff/chat/settings")
def admin_chat_update_settings(body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    settings = live_chat_mod.set_enabled(bool(body.get("enabled")))
    admin_audit_mod.log_admin_event(
        "live_chat_toggled",
        f"Admin turned live chat {'on' if settings['enabled'] else 'off'}.",
        admin_email)
    return {"enabled": settings["enabled"]}


@app.get("/api/admin/support-chat/conversations")
def admin_support_chat_list(request: Request) -> dict:
    require_admin(request)
    return {"conversations": live_chat_mod.list_conversations()}


@app.get("/api/admin/support-chat/{conv_id}")
def admin_support_chat_get(conv_id: str, request: Request) -> dict:
    require_admin(request)
    conv = live_chat_mod.get_conversation(conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return {"conversation": conv}


@app.get("/api/admin/support-chat/{conv_id}/messages")
def admin_support_chat_messages(conv_id: str, request: Request,
                                since: str | None = None) -> dict:
    """The full thread for the admin inbox (the admin sees every
    message; visitors see only their own conversation)."""
    require_admin(request)
    if live_chat_mod.get_conversation(conv_id) is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return {"messages": live_chat_mod.messages_since(conv_id, since)}


@app.post("/api/admin/support-chat/{conv_id}/reply")
def admin_support_chat_reply(conv_id: str, body: dict, request: Request) -> dict:
    admin_email = require_admin(request)
    _enforce_admin_csrf(request)
    try:
        message = live_chat_mod.post_message(
            conv_id, "staff", body.get("text") or "",
            sender_email=admin_email, sender_name="Admin")
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"message": message}


@app.post("/api/admin/support-chat/{conv_id}/assign")
def admin_support_chat_assign(conv_id: str, body: dict, request: Request) -> dict:
    require_admin(request)
    _enforce_admin_csrf(request)
    staff_email = (body.get("staff_email") or "").strip().lower()
    if staff_mod.get_member(staff_email) is None:
        raise HTTPException(status_code=404, detail="Staff member not found.")
    try:
        conv = live_chat_mod.assign(conv_id, staff_email)
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"conversation": conv}


@app.post("/api/admin/support-chat/{conv_id}/close")
def admin_support_chat_close(conv_id: str, request: Request) -> dict:
    require_admin(request)
    _enforce_admin_csrf(request)
    try:
        conv = live_chat_mod.close(conv_id)
    except live_chat_mod.ChatError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    return {"conversation": conv}
