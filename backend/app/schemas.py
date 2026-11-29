"""Pydantic request/response schemas for ShortSage API (Phase 1)."""
from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: EmailStr
    # No min_length here on purpose: auth_password.validate_password
    # produces the exact missing-rule message ("At least 8 characters"),
    # while Pydantic's generic "String should have at least 8
    # characters" would hide which rule failed.
    password: str = Field(..., max_length=128)
    # 4-digit recovery PIN (MPIN). Required when the PIN system is
    # enabled (admin toggle); validated in the register handler, not
    # by Pydantic, so the error message names the PIN rule exactly.
    pin: str | None = None
    # Terms agreement: the register form shows a required "I agree to
    # the Terms of Service and Privacy Policy" checkbox; the backend
    # refuses registration without it (422) and records the agreement
    # in terms_agreements.json after sign-up succeeds.
    agreed_to_terms: bool = False
    # Referral code from a ?ref=CODE link, applied server-side at
    # signup (see register()). Never trusted from anywhere else: the
    # standalone /api/referrals/apply endpoint only accepts the
    # signed-in user's own identity.
    referral_code: str | None = None
    # Cloudflare Turnstile token from the login/register widget.
    # Required by the backend ONLY when Turnstile is configured;
    # otherwise ignored (no bot check exists until keys are set).
    turnstile_token: str | None = None
    # Device fingerprint (frontend-computed, optional): the PRIMARY
    # device identifier — it survives clearing cookies/localStorage,
    # where the X-Device-Id header does not. Only its SHA-256 hash is
    # ever stored (devices.py). One account per fingerprint, same rule
    # as the device ID.
    device_fingerprint: str | None = None
    # Phone number for signup (E.164 or local). Only used when the
    # phone_verification flag is ON: then it must already be OTP-
    # verified (send-otp -> verify-otp) before register succeeds.
    # When the flag is OFF it is ignored.
    phone: str | None = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    # Cloudflare Turnstile token — required only when Turnstile is
    # configured (see RegisterRequest).
    turnstile_token: str | None = None
    # Device fingerprint (see RegisterRequest): accepted on login too,
    # enforced with the same one-account-per-fingerprint rule.
    device_fingerprint: str | None = None


class PasswordStrengthRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=128)
    identity: str | None = None


class ChangePasswordRequest(BaseModel):
    email: EmailStr
    old_password: str = Field(..., min_length=1, max_length=128)
    # Same as RegisterRequest: no min_length — validate_password gives
    # the exact missing rule instead of Pydantic's generic message.
    new_password: str = Field(..., max_length=128)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr
    # Cloudflare Turnstile token — required only when Turnstile is
    # configured (see RegisterRequest).
    turnstile_token: str | None = None


class AdminLoginRequest(BaseModel):
    """Separate admin login (email + password) for /handrika/login.
    Not the user sign-in — the admin is a single operator account."""
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)
    totp_code: str | None = None


class AdminLoginResponse(BaseModel):
    email: str
    expires_in: int


class VerifyResetCodeRequest(BaseModel):
    email: EmailStr
    code: str = Field(..., min_length=6, max_length=6)


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    # Either the 6-digit email code OR a PIN reset token (from
    # /api/auth/verify-pin). One of the two must be present.
    code: str | None = Field(default=None, min_length=6, max_length=6)
    pin_reset_token: str | None = None
    new_password: str = Field(..., min_length=8, max_length=128)


class VerifyPinRequest(BaseModel):
    email: EmailStr
    pin: str = Field(..., min_length=4, max_length=4)


class SetPinRequest(BaseModel):
    # Current PIN — required when one already exists. Omitted when
    # setting a PIN for the first time.
    current_pin: str | None = Field(default=None, min_length=4, max_length=4)
    new_pin: str = Field(..., min_length=4, max_length=4)


class PinClearRequest(BaseModel):
    email: EmailStr


class AuthMethodsResponse(BaseModel):
    email_verification_enabled: bool
    pin_enabled: bool
    google_login_enabled: bool


class AuthMethodsUpdate(BaseModel):
    email_verification_enabled: bool | None = None
    pin_enabled: bool | None = None
    google_login_enabled: bool | None = None


class ForgotPasswordResponse(BaseModel):
    detail: str
    # Which recovery methods are available for this request:
    # "pin" and/or "email_code".
    methods: list[str] = []


class GoogleAuthRequest(BaseModel):
    id_token: str | None = None
    # Device fingerprint (see RegisterRequest): accepted on Google
    # sign-in too, enforced with the same one-account rule.
    device_fingerprint: str | None = None


class PhoneSendOtpRequest(BaseModel):
    """POST /api/auth/phone/send-otp: request a 6-digit SMS OTP."""
    phone: str = Field(..., min_length=7, max_length=20)


class PhoneVerifyOtpRequest(BaseModel):
    """POST /api/auth/phone/verify-otp: verify a 6-digit SMS OTP."""
    phone: str = Field(..., min_length=7, max_length=20)
    otp: str = Field(..., min_length=6, max_length=6)


class PhoneSettingsUpdate(BaseModel):
    """PATCH /api/admin/phone-verification/settings. All optional;
    only the fields sent change. Credentials are encrypted at rest
    and are NEVER returned by the GET."""
    provider: str | None = None  # "twilio" | "msg91" | "mock"
    twilio_sid: str | None = None
    twilio_token: str | None = None
    twilio_from: str | None = None
    msg91_auth_key: str | None = None
    msg91_sender: str | None = None


class PhoneTestSendRequest(BaseModel):
    """POST /api/admin/phone-verification/test-send: admin-only test SMS."""
    phone: str = Field(..., min_length=7, max_length=20)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=1, max_length=2000)


class MessageResponse(BaseModel):
    detail: str


class SendVerificationRequest(BaseModel):
    email: EmailStr


class ValidateClipsRequest(BaseModel):
    plan_slug: str
    requested_clips: int = Field(..., ge=1, le=20)


class RetentionRequest(BaseModel):
    # Null = Permanent (no auto-delete). Must be in the plan's retention_options.
    retention_days: int | None = Field(default=None, ge=1, le=365)


class CreateProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    plan_slug: str = "starter"
    # Null = Permanent; omit (default) = plan default retention.
    retention_days: int | None = Field(default=None, ge=1, le=365)
    retention_set: bool = False
    # Phase 7: the team workspace the project belongs to. Omitted =
    # the caller's personal workspace (or none, pre-migration).
    workspace_id: str | None = None


class UpdateProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)


class SmtpSettingsUpdate(BaseModel):
    smtp_host: str | None = None
    smtp_port: int | None = Field(default=None, ge=1, le=65535)
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_use_tls: bool | None = None


class ReferralApplyRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=32)
    # No referee_email any more: the referee is always the signed-in
    # caller (see referrals_apply). Accepting an email from the body
    # let anyone attach their code to somebody else's account.
    device_id: str | None = None


class ReferralSettingsUpdate(BaseModel):
    max_referrals_per_user: int | None = Field(default=None, ge=0, le=100)
    referrer_reward_minutes: int | None = Field(default=None, ge=0)
    referrer_reward_credits: int | None = Field(default=None, ge=0)
    referee_reward_minutes: int | None = Field(default=None, ge=0)
    referee_reward_credits: int | None = Field(default=None, ge=0)
    upgrade_bonus_credits: int | None = Field(default=None, ge=0)


class ReferralCodeAction(BaseModel):
    code: str = Field(..., min_length=1, max_length=32)


class UpgradeBonusRequest(BaseModel):
    referee_email: str


class DeviceCheckRequest(BaseModel):
    email: str


class ClipCaptionRequest(BaseModel):
    language: str = Field(..., min_length=2, max_length=12)
    text: str = Field(..., min_length=1, max_length=20000)


class ClipRatioRequest(BaseModel):
    """Pick a video ratio for a clip. plan_slug defaults to starter —
    in production it comes from the user's subscription, not the client."""
    ratio: str = Field(..., min_length=3, max_length=8)
    plan_slug: str = "starter"


class CountrySetRequest(BaseModel):
    country: str = Field(..., min_length=2, max_length=2)


class DeviceUnbindRequest(BaseModel):
    device_id: str = Field(..., min_length=1)
    reason: str = Field(default="", max_length=300)


class ForensicRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=200)


class CreateJobRequest(BaseModel):
    video_name: str = Field(..., min_length=1, max_length=300)
    project_id: str | None = None
    duration_sec: float | None = Field(default=None, ge=0)
    size_mb: float | None = Field(default=None, ge=0)
    total_clips: int | None = Field(default=None, ge=1, le=20)


class HighlightClip(BaseModel):
    """One clip range the user picked (or the AI suggested). The
    server re-validates start/end against the real video length and
    the plan cap — client timestamps are never trusted. ``score`` is
    the AI virality score 0-100 (None for manual clips); it survives
    a save round-trip so the score is not lost when the user edits
    the selection."""
    start: float = Field(..., ge=0)
    end: float = Field(..., ge=0)
    title: str = Field(default="Highlight", max_length=120)
    reason: str = Field(default="", max_length=300)
    score: int | None = Field(default=None, ge=0, le=100)
    score_reason: str = Field(default="", max_length=200)


class HighlightsUpdateRequest(BaseModel):
    selected: list[HighlightClip] = Field(default_factory=list, max_length=20)


class MomentSearchRequest(BaseModel):
    """Prompt-to-clip: a moment or topic in plain words."""
    prompt: str = Field(default="", max_length=200)


class RecipeApplyRequest(BaseModel):
    """Recipes: apply a one-tap preset to a project. The slug is
    validated against the server's recipe list — an unknown slug
    is a 422. The server stores the recipe's settings on the
    project; the client never sends settings itself."""
    recipe: str = Field(default="")


class AiSettingsUpdate(BaseModel):
    """Admin stores AI provider keys. Each key is write-only — no GET
    ever returns it. `api_key` is the primary provider;
    `openrouter_api_key` is the free fallback provider (used only
    when the primary fails). At least one must be present."""
    api_key: str | None = Field(default=None, min_length=1, max_length=500)
    openrouter_api_key: str | None = Field(default=None, min_length=1, max_length=500)


class CustomProviderCreate(BaseModel):
    """Admin adds a custom OpenAI-compatible AI provider. The key is
    write-only — no GET ever returns it. `base_url` is the API base
    (e.g. https://api.openai.com/v1) or the full /chat/completions
    URL; `model` is the model name the provider serves."""
    name: str = Field(..., min_length=1, max_length=80)
    base_url: str = Field(..., min_length=1, max_length=500)
    model: str = Field(..., min_length=1, max_length=200)
    api_key: str = Field(..., min_length=1, max_length=2000)
    enabled: bool = True


class CustomProviderUpdate(BaseModel):
    """Partial update of a custom provider. `api_key: None` (or
    absent) keeps the stored key; a non-empty key replaces it."""
    name: str | None = Field(default=None, min_length=1, max_length=80)
    base_url: str | None = Field(default=None, min_length=1, max_length=500)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    api_key: str | None = Field(default=None, min_length=1, max_length=2000)
    enabled: bool | None = None


class CustomProviderReorder(BaseModel):
    """New chain order: the full list of provider ids, each exactly
    once, in the order they should be tried."""
    ids: list[str] = Field(..., min_length=1, max_length=50)


class TurnstileSettingsUpdate(BaseModel):
    """Admin stores Cloudflare Turnstile keys. Both are write-only —
    no GET ever returns the secret, and the site key is only ever
    returned by the public site-key endpoint. At least one must be
    present; the bot check runs only once BOTH are set AND the admin
    switch (enabled) is on."""
    site_key: str | None = Field(default=None, min_length=1, max_length=200)
    secret_key: str | None = Field(default=None, min_length=1, max_length=500)
    enabled: bool | None = None


class RenderRequest(BaseModel):
    """Start rendering the project's SAVED clip selection. ratio_id and
    caption_code are optional — the saved ratio choice (or the 9:16
    default) and the analysis language are used when omitted.
    clip_titles optionally narrows the render to a subset of the
    saved selection, matched by title. caption_only / crop_only mark
    a re-render that changes only captions or the crop: it never
    re-runs transcription and never charges transcription minutes."""
    ratio_id: str | None = Field(default=None, max_length=20)
    caption_code: str | None = Field(default=None, max_length=20)
    clip_titles: list[str] | None = Field(default=None, max_length=20)
    caption_only: bool = False
    crop_only: bool = False
    animation: str | None = Field(default=None, max_length=20)  # Opus-style: clip animation (none/zoom_in/zoom_out/pan_left/pan_right/punch_in)


class ClipDurationRequest(BaseModel):
    """The user picks the max length of each clip: one of 15, 30, 60,
    90, 120, 180 seconds (default 60). The server validates the
    choice — anything else is a 422."""
    max_clip_sec: int = Field(...)


class TrimClipRequest(BaseModel):
    """Trim one rendered clip to a new start/end (seconds, in the
    source video's timeline). Same bounds as a highlight: at least
    3s, at most 180s, inside the video."""
    start: float = Field(..., ge=0)
    end: float = Field(..., ge=0)


class ReorderClipsRequest(BaseModel):
    """New display order: every clip id of the project, exactly once."""
    clip_ids: list[str] = Field(..., min_length=1, max_length=20)


class CombineClipsRequest(BaseModel):
    """Combine rendered clips into ONE video, in the given order.
    At least 2 clips, at most 20, each exactly once. ``transition``
    (Opus-style features): how one clip flows into the next —
    cut (hard join, the old behaviour), crossfade, dip or slide."""
    clip_ids: list[str] = Field(..., min_length=1, max_length=20)
    title: str | None = Field(default=None, max_length=120)
    transition: str | None = Field(default=None, max_length=20)


class CombinedVideo(BaseModel):
    """One combined video — real MP4 on disk, FFprobe-validated.
    The original clips are never changed or deleted."""
    id: str
    project_id: str
    title: str
    clip_ids: list[str]
    clip_titles: list[str]
    status: str
    duration_sec: float
    width: int
    height: int
    size_bytes: int
    has_audio: bool
    video_url: str
    srt_url: str
    created_at: str


class RenderedClip(BaseModel):
    """One rendered clip — a real MP4 on disk, FFprobe-validated."""
    id: str
    project_id: str
    title: str
    start: float
    end: float
    duration_sec: float
    ratio: str
    ratio_label: str
    caption_code: str
    width: int
    height: int
    size_bytes: int
    has_audio: bool
    watermark_on: bool
    forensic_code: str
    forensic_embedded: bool = False
    status: str
    score: int | None = None
    score_reason: str = ""
    order: int | None = None
    trimmed: bool = False
    trimmed_from: dict | None = None
    video_url: str
    srt_url: str
    created_at: int


class YoutubeClientRequest(BaseModel):
    """Admin stores the Google OAuth client (desktop type) used for
    YouTube publishing. Write-only — no GET ever returns the secret."""
    client_id: str = Field(..., min_length=1, max_length=200)
    client_secret: str = Field(..., min_length=1, max_length=200)


class YoutubeExchangeRequest(BaseModel):
    """The auth code the admin copied from the Google consent redirect
    URL (localhost does not load — the code sits in the address bar)."""
    code: str = Field(..., min_length=1, max_length=500)


class YoutubePublishRequest(BaseModel):
    """Publish one rendered clip to YouTube. Privacy defaults to
    private — the app never publishes publicly without being told.
    Hashtags are YouTube tags (at most 30, from the clip's social
    text unless the user edits them)."""
    title: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=5000)
    privacy: str = Field(default="private", max_length=20)
    tags: list[str] = Field(default_factory=list)


class CleanClipRequest(BaseModel):
    """Clean one rendered clip: remove silences and/or filler words.
    Both off is a 422 — the preview tells the user what would
    change first. Strength: gentle / normal / strong."""
    remove_silence: bool = False
    remove_fillers: bool = False
    strength: str = Field(default="normal", max_length=20)


class LibraryItemRequest(BaseModel):
    """Add one library item (music, sound effect or motion graphic)
    to a clip or a project. Music: item_id only (+ volume). SFX:
    item_id + start_sec (+ volume). Overlay: style for a built-in
    graphic or item_id for a stock animation (+ position, start_sec,
    duration_sec)."""
    kind: str = Field(default="", max_length=20)
    item_id: str | None = Field(default=None, max_length=120)
    style: str | None = Field(default=None, max_length=40)
    position: str | None = Field(default=None, max_length=20)
    start_sec: float | None = None
    duration_sec: float | None = None
    volume: float | None = None


class FillerWordsUpdate(BaseModel):
    """Admin replaces one language's filler list. Plain words only,
    at most 200 — the list is what the cleaner is allowed to cut."""
    words: list[str] = Field(default_factory=list)


class PublishSettingsUpdate(BaseModel):
    """Admin patch for the publish + cleaning settings. Every field
    is optional; only the fields sent change. Ranges are checked by
    the settings store (422 with a plain message)."""
    youtube_audit_status: str | None = Field(default=None, max_length=20)
    youtube_daily_quota_units: int | None = None
    youtube_max_uploads_per_user_per_day: int | None = None
    youtube_auto_post_enabled: bool | None = None
    silence_threshold_db: float | None = None
    silence_min_seconds: float | None = None
    silence_padding_seconds: float | None = None
    max_remove_share: float | None = None
    min_clip_seconds: float | None = None
    # Phase 3 — per-platform review/audit status, kill switches,
    # daily post budgets, per-user daily caps, scheduler, signed URLs.
    instagram_review_status: str | None = Field(default=None, max_length=20)
    facebook_review_status: str | None = Field(default=None, max_length=20)
    tiktok_audit_status: str | None = Field(default=None, max_length=20)
    instagram_auto_post_enabled: bool | None = None
    facebook_auto_post_enabled: bool | None = None
    tiktok_auto_post_enabled: bool | None = None
    instagram_daily_budget_posts: int | None = None
    facebook_daily_budget_posts: int | None = None
    tiktok_daily_budget_posts: int | None = None
    instagram_max_uploads_per_user_per_day: int | None = None
    facebook_max_uploads_per_user_per_day: int | None = None
    tiktok_max_uploads_per_user_per_day: int | None = None
    scheduler_enabled: bool | None = None
    signed_url_ttl_minutes: int | None = None
    max_scheduled_posts_default: int | None = None


class MetaClientRequest(BaseModel):
    """Admin stores the Meta developer app credentials (app ID + app
    secret from developers.facebook.com) used for per-user Instagram
    and Facebook connections. Write-only — no GET ever returns the
    secret."""
    app_id: str = Field(..., min_length=1, max_length=200)
    app_secret: str = Field(..., min_length=1, max_length=200)


class MetaExchangeRequest(BaseModel):
    """The auth code from the Meta consent redirect URL (the code sits
    in the address bar). provider is "instagram" (Instagram Login)
    or "facebook" (Facebook Login). state must be the one-time token
    issued to this user by GET /api/connections/meta/auth-url."""
    code: str = Field(..., min_length=1, max_length=500)
    provider: str = Field(default="instagram", max_length=20)
    redirect_uri: str = Field(default="", max_length=500)
    state: str = Field(default="", max_length=200)


class MetaSelectPageRequest(BaseModel):
    """After the Meta code exchange, the user picks which Page to
    publish to (Facebook) or which linked Instagram account (via the
    Page). page_id must be one of the Pages from the exchange."""
    page_id: str = Field(..., min_length=1, max_length=100)


class PublishRequest(BaseModel):
    """Publish one rendered clip to any platform, now or scheduled.
    platform: youtube | instagram | facebook | tiktok. scheduled_for
    (ISO timestamp) + timezone schedule it instead of posting now.
    privacy: YouTube private/unlisted/public; TikTok SELF_ONLY /
    MUTUAL_FOLLOW_FRIENDS / FOLLOWER_OF_CREATOR / PUBLIC_TO_EVERYONE
    (Instagram/Facebook Reels are always public). TikTok's audit UX:
    commercial_content + music_consent + is_aigc are shown in the
    dialog and stored on the job."""
    platform: str = Field(default="youtube", max_length=20)
    title: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=5000)
    privacy: str = Field(default="private", max_length=30)
    tags: list[str] = Field(default_factory=list)
    page_id: str | None = Field(default=None, max_length=100)
    commercial_content: bool = False
    music_consent: bool = True
    is_aigc: bool = False
    idempotency_key: str | None = Field(default=None, max_length=100)
    scheduled_for: str | None = Field(default=None, max_length=40)
    timezone: str | None = Field(default=None, max_length=60)


class RescheduleRequest(BaseModel):
    """Move a scheduled job to a new time (must be in the future)."""
    scheduled_for: str = Field(..., min_length=1, max_length=40)
    timezone: str | None = Field(default=None, max_length=60)


class InstagramPublishRequest(BaseModel):
    """Publish one rendered clip as an Instagram Reel. The account must
    be one of the linked accounts (see GET /api/publish/instagram/
    accounts); the caption is the reel caption, at most 2200 chars."""
    account_id: str = Field(..., min_length=1, max_length=100)
    caption: str = Field(default="", max_length=2200)


class FacebookPublishRequest(BaseModel):
    """Publish one rendered clip as a Facebook Reel — either to the
    user's personal profile or to a Page they manage. `destination`
    is "personal" or the Page id; the caption is the reel caption."""
    destination: str = Field(default="personal", max_length=100)
    caption: str = Field(default="", max_length=5000)


class TiktokClientRequest(BaseModel):
    """Admin stores the TikTok OAuth client (client key + client secret
    from the ShortSage app at developers.tiktok.com) used for TikTok
    publishing. Write-only — no GET ever returns the secret."""
    client_key: str = Field(..., min_length=1, max_length=200)
    client_secret: str = Field(..., min_length=1, max_length=200)


class TiktokExchangeRequest(BaseModel):
    """The auth code the admin copied from the TikTok consent redirect
    URL (localhost does not load — the code sits in the address bar)."""
    code: str = Field(..., min_length=1, max_length=500)


class TiktokPublishRequest(BaseModel):
    """Publish one rendered clip to TikTok as a Direct Post. Privacy
    defaults to SELF_ONLY ("Only me") — the app never publishes
    publicly without being told. Title is the video caption, at most
    2200 characters (TikTok counts UTF-16 units)."""
    title: str | None = Field(default=None, max_length=2200)
    privacy: str = Field(default="SELF_ONLY", max_length=30)


class SocialLinksUpdate(BaseModel):
    """Admin sets the company's public social profile links shown in
    the site footer. Any field left empty (or omitted) hides that icon."""
    youtube: str | None = Field(default=None, max_length=500)
    instagram: str | None = Field(default=None, max_length=500)
    twitter: str | None = Field(default=None, max_length=500)
    facebook: str | None = Field(default=None, max_length=500)


class ReportProgressRequest(BaseModel):
    """Worker report: stage + how far through it (0..1). The percent
    moves only because the worker said so — never from a timer."""
    stage: str = Field(..., min_length=1, max_length=40)
    stage_fraction: float | None = Field(default=None, ge=0, le=1)
    message: str | None = Field(default=None, max_length=300)
    current_clip: int | None = Field(default=None, ge=1)
    total_clips: int | None = Field(default=None, ge=1, le=20)
    error: str | None = Field(default=None, max_length=500)


# --- Phase 6: credits, payments, flags, versions ---------------------------

class PaymentOrderRequest(BaseModel):
    """Start a payment: pick a gateway + plan + billing. The amount
    and currency are computed server-side from plans.json and the
    user's country — the client never sends them. The optional phone
    number is only used where a gateway requires it (Easybuzz) and
    is never used for pricing."""
    gateway: str = Field(..., min_length=1, max_length=20)
    plan_slug: str = Field(..., min_length=1, max_length=40)
    billing: str = Field(default="monthly", min_length=1, max_length=10)
    phone: str | None = Field(default=None, max_length=20)


class GatewayPriorityUpdate(BaseModel):
    """Admin sets the gateway fallback priority. Must list every
    gateway exactly once."""
    order: list[str] = Field(..., min_length=1, max_length=20)


class GatewayKeysUpdate(BaseModel):
    """Admin saves gateway keys. Only the fields for that gateway
    are accepted; everything is write-only and stored 0600.
    `enabled` switches the gateway on/off without touching keys."""
    enabled: bool | None = Field(default=None)
    key_id: str | None = Field(default=None, max_length=200)
    key_secret: str | None = Field(default=None, max_length=500)
    app_id: str | None = Field(default=None, max_length=200)
    secret_key: str | None = Field(default=None, max_length=500)
    mid: str | None = Field(default=None, max_length=100)
    merchant_key: str | None = Field(default=None, max_length=500)
    key: str | None = Field(default=None, max_length=200)
    salt: str | None = Field(default=None, max_length=500)
    publishable_key: str | None = Field(default=None, max_length=200)
    webhook_secret: str | None = Field(default=None, max_length=500)
    website_name: str | None = Field(default=None, max_length=100)
    client_id: str | None = Field(default=None, max_length=200)
    client_secret: str | None = Field(default=None, max_length=500)
    merchant_id: str | None = Field(default=None, max_length=100)
    salt_key: str | None = Field(default=None, max_length=500)
    salt_index: str | None = Field(default=None, max_length=10)
    webhook_id: str | None = Field(default=None, max_length=200)


class CreditsGrantRequest(BaseModel):
    """Admin top-up: add minutes/clips that never reset."""
    email: str = Field(..., min_length=3, max_length=200)
    minutes: float = Field(default=0, ge=0, le=100000)
    clips: int = Field(default=0, ge=0, le=1000000)
    reason: str = Field(default="Admin top-up", max_length=200)


class CreditsAdjustRequest(BaseModel):
    """Admin adjust: change the granted top-up bucket (positive or
    negative). Only granted amounts can be removed — plan quota is
    never touched, and the balance never goes below zero."""
    email: str = Field(..., min_length=3, max_length=200)
    minutes_delta: float = Field(default=0, ge=-100000, le=100000)
    clips_delta: int = Field(default=0, ge=-1000000, le=1000000)
    reason: str = Field(default="Admin adjustment", max_length=200)


class SetUserPlanRequest(BaseModel):
    """Admin sets a user's plan (or a verified payment does)."""
    plan_slug: str = Field(..., min_length=1, max_length=40)
    billing: str = Field(default="monthly", min_length=1, max_length=10)


class BanUserRequest(BaseModel):
    """Admin bans a user (Part 6). The reason is REQUIRED — a ban
    without one is a 422, so every banned account carries an
    explanation the user can be shown."""
    reason: str = Field(..., min_length=1, max_length=500)


class AutoBanSettingsUpdate(BaseModel):
    """Admin sets the auto-ban threshold (Part 6): how many temporary
    anti-cheat blocks an email identity gets before it auto-bans.
    1–10; anything else is a 422."""
    auto_ban_after_blocks: int = Field(..., ge=1, le=10)


class AnticheatSettingsUpdate(BaseModel):
    """Admin sets the anti-cheat thresholds (redesign 2026-11-27).
    Changing them needs confirmation (confirm=true). The ban limit
    rejects values below 2 — it is the number of temporary actor
    blocks in 30 days that flags the actor for a MANUAL ban review,
    never an automatic ban. Optional ban_cache_ttl_seconds
    (durable W6): the ban-cache TTL, 15–30s; omitted = leave
    unchanged."""
    flag_points: int | None = Field(default=None, ge=1)
    block_points: int | None = Field(default=None, ge=1)
    block_hours: int | None = Field(default=None, ge=1, le=24)
    ban_limit: int | None = Field(default=None, ge=2, le=10)
    ban_cache_ttl_seconds: int | None = Field(default=None, ge=15, le=30)
    confirm: bool = False


class AnticheatEmailRequest(BaseModel):
    """Admin action on one account (unlock / unban)."""
    email: EmailStr


class AnticheatSuspendRequest(BaseModel):
    """Admin suspends an account pending review. Reason required."""
    email: EmailStr
    reason: str = Field(..., min_length=1, max_length=500)
    evidence: str | None = Field(default=None, max_length=1000)


class AnticheatDecideSuspensionRequest(BaseModel):
    """Admin decides a pending suspension: lift or confirm."""
    suspension_id: int
    decision: str = Field(..., min_length=1, max_length=10)


class AnticheatBanRequest(BaseModel):
    """Admin bans an account. Reason required."""
    email: EmailStr
    reason: str = Field(..., min_length=1, max_length=500)


class FlagsUpdateRequest(BaseModel):
    """Admin flips feature flags. Unknown flag names are rejected."""
    flags: dict[str, bool] = Field(...)


class RefundRequest(BaseModel):
    """Admin refunds a paid order. The amount is always the STORED
    order amount (full refund) — the client never sends an amount."""
    reason: str | None = Field(default=None, max_length=300)


class NotificationBroadcastRequest(BaseModel):
    """Admin broadcasts an announcement to a segment of users
    ("all" | "paid" | "free" | one email address). Fanned out into
    one notification row per recipient, so each user has their own
    read state. This is also how a new release / new Terms version
    is announced — the broadcast IS the trigger."""
    audience: str = Field(..., min_length=1, max_length=200)
    type: str = Field(default="update", min_length=1, max_length=20)
    title: str = Field(..., min_length=1, max_length=120)
    body: str = Field(..., min_length=1, max_length=1000)
    link: str | None = Field(default=None, max_length=300)


class BetaFeatureCreate(BaseModel):
    """Admin creates a beta feature. Rollout percents are per tier:
    free 0-100 (default 0 — never all free users), paid 0-100
    (default 100 — all paid users)."""
    name: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    enabled: bool = False
    free_rollout_percent: int = Field(default=0, ge=0, le=100)
    paid_rollout_percent: int = Field(default=100, ge=0, le=100)


class BetaFeatureUpdate(BaseModel):
    """Admin patches a beta feature. Only given fields change.
    Flipping disabled -> enabled notifies the users who get it."""
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None
    free_rollout_percent: int | None = Field(default=None, ge=0, le=100)
    paid_rollout_percent: int | None = Field(default=None, ge=0, le=100)
