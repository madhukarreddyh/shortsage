const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export type Plan = {
  slug: string; name: string;
  /** Prices are MINOR units (paise / cents). The PUBLIC plans
   *  endpoint nulls the non-resolved currency's fields, so the
   *  browser literally cannot render the wrong currency (Indian
   *  visitors see only INR, foreign only USD). A "contact" plan
   *  (Business) has null prices in both currencies — no list price,
   *  no checkout. The admin endpoint returns both currencies. */
  price_monthly_inr_paise: number | null; price_yearly_total_inr_paise: number | null;
  price_monthly_usd_cents: number | null; price_yearly_total_usd_cents: number | null;
  /** Yearly per-month equivalents (minor units), derived server-side
   *  from the stored yearly totals (total / 12). */
  price_yearly_monthly_equiv_inr_paise: number | null; price_yearly_monthly_equiv_usd_cents: number | null;
  /** Yearly totals in major units (₹ / $), derived server-side. */
  yearly_total_inr: number | null; yearly_total_usd: number | null;
  yearly_monthly_inr: number | null; yearly_monthly_usd: number | null;
  /** The AUTO yearly discount (%), used only when no yearly total
   *  is stored. It can never represent both currencies (Studio Pro:
   *  INR 20.04%, USD 16.6667%) — displays must use save_pct_* below. */
  yearly_discount_pct: number;
  yearly_discount_pct_inr: number | null; yearly_discount_pct_usd: number | null;
  /** The "Save X%" badge, calculated on the server from the real
   *  prices: (monthly - yearly_equiv) / monthly, rounded. Studio
   *  Pro: 20% in INR, 17% in USD. Never hardcode a badge. */
  save_pct_inr: number | null; save_pct_usd: number | null;
  yearly_enabled: boolean;
  /** The ONLY minute limit: weekly processing minutes. There is
   *  no daily minute limit and no monthly minute or clip limit —
   *  the public plans endpoint no longer returns them. */
  weekly_minutes?: number | null;
  /** Admin-only fair-use limits — NEVER shown on any user-facing
   *  page (pricing, plan cards, compare table, FAQ). Optional
   *  until the backend ships them. */
  hidden_max_clips_per_project?: number | null;
  safety_max_clips_per_project?: number | null;
  safety_max_clips_per_day?: number | null;
  safety_max_concurrent_jobs?: number | null;
  safety_max_rerenders_per_clip_per_day?: number | null;
  safety_max_render_seconds_per_day?: number | null;
  max_video_minutes: number; max_upload_mb: number; storage_gb: number;
  retention_days: number | null; retention_options: (number | null)[];
  /** DISPLAY height (720 or 1080) — no user-facing display ever
   *  prints a label above 1080p and the literal "4K" never appears.
   *  The RENDER cap is `quality` below (2160x3840 = 4K stays for
   *  Studio Pro / Business); the display value never caps rendering. */
  max_export_height: number;
  quality: string; watermark: boolean;
  translation_enabled: boolean; priority_queue: boolean;
  caption_editing: boolean; srt_download: boolean;
  razorpay_plan_id_monthly: string | null; razorpay_plan_id_yearly: string | null;
  live_watch: boolean; seats: number; is_active: boolean; features: string[];
  /** YouTube auto-post (Phase 2): Creator and above can publish a
   *  rendered clip to their own YouTube account; Free cannot. The
   *  server enforces it — the UI only hides the button. */
  auto_post_enabled: boolean;
  /** "fixed" = normal checkout; "contact" = custom pricing (no price
   *  shown, no checkout — the button goes to the contact form). */
  pricing_mode: 'fixed' | 'contact';
  /** The pricing pages show the "Most popular" badge on this plan. */
  is_popular: boolean; sort_order: number;
};

/** Honest output quality for a project (real 4K, 2026-11-23): the
 *  detected source resolution + what a render REALLY produces on the
 *  user's plan (min(source, plan cap) — never upscaled) + what their
 *  balance covers at that quality. "True 4K" appears only when the
 *  source really is 4K and the plan allows it; otherwise the label
 *  names the true quality ("up to 1080p"). */
export type QualityInfo = {
  source_width: number | null;
  source_height: number | null;
  source_label: string | null;
  output_width: number;
  output_height: number;
  output_label: string;
  quality_multiplier: number;
  is_true_4k: boolean;
  plan_slug: string;
  minutes_remaining: number;
  effective_minutes: number;
  effective_minutes_text: string;
};

export type Project = {
  id: string; name: string; plan_slug: string; status: string;
  original_filename: string | null; duration_sec: number | null;
  width: number | null; height: number | null; size_bytes: number | null;
  mime: string | null; storage_backend: string | null; job_id: string | null;
  retention_days: number | null; expires_at: string | null; created_at: string;
  max_clip_sec?: number | null;
  quality?: QualityInfo | null;
};

export function retentionLabel(days: number | null): string {
  return days === null ? 'Permanent' : `${days} days`;
}

/** Export quality label — the TRUE label, admin config only (the
 *  admin plans page needs the real value to set it). Customer-facing
 *  plan displays must use displayQuality() in pricing-utils (capped
 *  at 1080p, never "4K"). quality is the plan's MAX resolution:
 *  2160p is a max, never forced — a clip renders at source
 *  resolution when the source is lower, and is never upscaled beyond
 *  the source. */
export function qualityLabel(quality: string): string {
  switch (quality) {
    case '720x1280': return '720p (720x1280)';
    case '1080x1920': return '1080p (1080x1920)';
    case '2160x3840': return '2160p (2160x3840)';
    default: return quality;
  }
}

export const QUALITY_OPTIONS = [
  { value: '720x1280', label: '720p (720x1280)' },
  { value: '1080x1920', label: '1080p (1080x1920)' },
  { value: '2160x3840', label: '2160p (2160x3840)' },
];

export async function fetchPlans(country?: string): Promise<Plan[]> {
  // No-store: pricing must always reflect the admin-edited store immediately,
  // never a stale cached copy (a stale cache once hid the features field).
  // `country` is the visitor's resolved country (see resolveCurrency):
  // the public endpoint returns ONLY that currency's prices — the other
  // currency's fields are nulled server-side, so the browser literally
  // cannot render the wrong currency.
  const qs = country ? `?country=${encodeURIComponent(country)}` : '';
  const r = await fetch(`${API}/api/plans${qs}`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Plans request failed: ${r.status}`);
  return r.json() as Promise<Plan[]>;
}

/** A one-off processing-minutes pack (top-up). Prices are minor
 *  units, from the server store — never hardcoded. */
export type TopupPack = {
  id: string; name: string;
  price_inr_paise: number; price_usd_cents: number;
  minutes: number; valid_days: number;
  paid_plans_only: boolean; is_active: boolean;
};

export async function fetchTopupPacks(): Promise<TopupPack[]> {
  const r = await fetch(`${API}/api/billing/topup-packs`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Top-up packs request failed: ${r.status}`);
  return r.json() as Promise<TopupPack[]>;
}

/** Billing display settings (public): the GST line the pricing
 *  pages and the order summary show ("GST included" / "GST extra"),
 *  from the admin setting — never hardcoded. */
export type BillingSettings = { gst_mode: 'included' | 'extra'; gst_text: string };

export async function fetchBillingSettings(): Promise<BillingSettings> {
  const r = await fetch(`${API}/api/billing/settings`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Billing settings request failed: ${r.status}`);
  return r.json() as Promise<BillingSettings>;
}

export async function adminUpdateBillingSettings(gstMode: 'included' | 'extra'): Promise<BillingSettings> {
  const r = await fetch(`${API}/api/admin/billing/settings`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ gst_mode: gstMode }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Billing settings update failed (${r.status})`));
  return data as BillingSettings;
}

/** Admin: create Razorpay plans for every fixed-price plan that
 *  does not have one yet (or whose price changed — Razorpay plan
 *  amounts cannot be edited, so a price change creates a NEW plan).
 *  Returns the sync result per plan. */
export async function adminSyncRazorpayPlans(): Promise<{ synced: { slug: string; billing: string; razorpay_plan_id: string; created: boolean }[]; skipped: string[] }> {
  const r = await fetch(`${API}/api/admin/razorpay/sync-plans`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Razorpay sync failed (${r.status})`));
  return data as { synced: { slug: string; billing: string; razorpay_plan_id: string; created: boolean }[]; skipped: string[] };
}

export type ContactSubmission = {
  id: string;
  name: string;
  email: string;
  company: string | null;
  plan_interest: string;
  minutes_per_month: number | null;
  message: string;
  status: 'new' | 'replied';
  created_at: number;
  replied_at: number | null;
};

export type ContactCreateBody = {
  name: string;
  email: string;
  company?: string;
  plan_interest: string;
  minutes_per_month?: number | null;
  message: string;
};

/** Public contact form. No auth — the server validates and
 *  rate-limits it (5/hour per IP). */
export async function submitContact(body: ContactCreateBody): Promise<ContactSubmission> {
  const r = await fetch(`${API}/api/contact`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const detail = (await r.json().catch(() => null)) as { detail?: string } | null;
    throw new Error(detail?.detail ?? `Contact request failed: ${r.status}`);
  }
  return r.json() as Promise<ContactSubmission>;
}

export async function adminFetchContactSubmissions(): Promise<ContactSubmission[]> {
  const r = await fetch(`${API}/api/admin/contact`, { credentials: 'include', cache: 'no-store' });
  if (!r.ok) throw new Error(`Contact submissions request failed: ${r.status}`);
  return r.json() as Promise<ContactSubmission[]>;
}

export async function adminMarkContactReplied(id: string): Promise<ContactSubmission> {
  const r = await fetch(`${API}/api/admin/contact/${id}`, { method: 'PATCH', credentials: 'include' });
  if (!r.ok) throw new Error(`Mark replied failed: ${r.status}`);
  return r.json() as Promise<ContactSubmission>;
}

/** Offers — server-side, admin-configurable. The public endpoint
 *  returns only the offers live right now (enabled, not expired);
 *  the pricing page shows the "First month free" badge only while
 *  the launch offer is in that list. */
export type Offer = {
  id: string;
  name: string;
  description: string;
  kind: string;
  /** The admin-set discount: months_free (1–11) for
   *  first_yearly_month_free, percent (1–90) for
   *  first_yearly_percent_off. */
  months_free?: number | null;
  percent?: number | null;
  enabled: boolean;
  ends_at: string | null;
  created_at: number;
};

export type PublicOffer = {
  id: string;
  name: string;
  description: string;
  kind: string;
  months_free?: number | null;
  percent?: number | null;
  ends_at: string | null;
};

export async function fetchActiveOffers(): Promise<PublicOffer[]> {
  const r = await fetch(`${API}/api/offers`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Offers request failed: ${r.status}`);
  return r.json() as Promise<PublicOffer[]>;
}

export async function adminFetchOffers(): Promise<Offer[]> {
  const r = await fetch(`${API}/api/admin/offers`, { credentials: 'include' });
  if (!r.ok) throw new Error(`Offers request failed: ${r.status}`);
  return r.json() as Promise<Offer[]>;
}

export async function adminUpdateOffer(id: string, patch: Partial<Pick<Offer, 'name' | 'description' | 'enabled' | 'ends_at'>>): Promise<Offer> {
  const r = await fetch(`${API}/api/admin/offers/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(patch),
  });
  if (!r.ok) throw new Error(`Offer update failed: ${r.status}`);
  return r.json() as Promise<Offer>;
}

export async function adminCreateOffer(body: { id: string; name: string; description?: string; kind?: string; enabled?: boolean; ends_at?: string | null }): Promise<Offer> {
  const r = await fetch(`${API}/api/admin/offers`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`Offer create failed: ${r.status}`);
  return r.json() as Promise<Offer>;
}

export type AuthResult = { ok: boolean; detail: string; status: number; retry_after: number | null; data: unknown };

/** Error from an authenticated API call. `status` is the HTTP
 *  status (401 = session dead — the page sends the user to /login). */
export class ApiError extends Error {
  status: number;
  /** The raw `detail` from the error response — a dict
   *  {code, message, resets_at, action} on limit errors, a plain
   *  string on older endpoints. parseLimitDetail (lib/limits.ts)
   *  reads this; message is always the plain-language string. */
  detailObj?: unknown;
  constructor(status: number, message: string, detailObj?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detailObj = detailObj;
  }
}

function errorDetail(data: unknown, fallback: string): string {
  const d = (data as { detail?: string | Record<string, unknown> }).detail;
  if (d && typeof d === 'object') {
    const msg = (d as { message?: unknown }).message;
    if (typeof msg === 'string' && msg) return msg;
  }
  return String(d ?? fallback);
}

/** Authenticated fetch. Sends the Supabase access token (when a
 *  session exists) + the device id on every call. On a 401 it tries
 *  ONE token refresh and retries; if that fails too, the session is
 *  cleared and an ApiError(401) is thrown — the calling page then
 *  redirects to /login. Public pages never call this, so a 401 here
 *  always means "sign in again". */
export async function authenticatedFetch(path: string, init: RequestInit = {}): Promise<unknown> {
  const { authHeaders, refreshSession, clearSession } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const headers: Record<string, string> = {
    ...(init.body ? { 'Content-Type': 'application/json' } : {}),
    ...deviceHeaders(),
    ...authHeaders(),
    ...((init.headers as Record<string, string> | undefined) ?? {}),
  };
  let r = await fetch(`${API}${path}`, { ...init, headers, cache: 'no-store' });
  if (r.status === 401) {
    const refreshed = await refreshSession();
    if (refreshed) {
      const retryHeaders: Record<string, string> = { ...headers, ...authHeaders() };
      r = await fetch(`${API}${path}`, { ...init, headers: retryHeaders, cache: 'no-store' });
    }
  }
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) {
    clearSession();
    throw new ApiError(401, errorDetail(data, 'Your session expired. Sign in again.'), (data as { detail?: unknown }).detail);
  }
  if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Request failed (${r.status})`), (data as { detail?: unknown }).detail);
  return data;
}

/** The signed-in user behind the current token (GET /api/user/me).
 *  200 with a token, 401 without one or with a dead one. */
export async function fetchMe(): Promise<{ id: string; email: string; name: string | null }> {
  return (await authenticatedFetch('/api/user/me')) as { id: string; email: string; name: string | null };
}

/** Friendly "try again in X" text from a Retry-After value (seconds).
 * Used whenever the API answers 429 — login, register, forgot password. */
export function rateLimitMessage(retryAfter: number | null): string {
  if (retryAfter == null || retryAfter <= 0) return 'Too many attempts — please try again in a little while.';
  if (retryAfter < 60) return `Too many attempts — try again in ${retryAfter} second${retryAfter === 1 ? '' : 's'}.`;
  const mins = Math.ceil(retryAfter / 60);
  return `Too many attempts — try again in about ${mins} minute${mins === 1 ? '' : 's'}.`;
}

export function authErrorMessage(res: AuthResult): string {
  return res.status === 429 ? rateLimitMessage(res.retry_after) : res.detail;
}

export async function authRequest(path: string, body: Record<string, unknown>): Promise<AuthResult> {
  // One account per device: every register/login sends this browser's
  // device id (a random UUID in localStorage — see lib/device.ts).
  const { deviceHeaders } = await import('./device');
  const r = await fetch(`${API}${path}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', ...deviceHeaders() },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({ detail: 'Unexpected response from server.' }));
  const retryAfterRaw = r.headers.get('Retry-After');
  const retryAfter = retryAfterRaw == null ? null : Number.parseInt(retryAfterRaw, 10);
  return {
    ok: r.ok,
    detail: String(data.detail ?? data.message ?? `Request failed (${r.status})`),
    status: r.status,
    retry_after: Number.isFinite(retryAfter) ? retryAfter : null,
    // Full response body — login/register/refresh carry the session
    // ({access_token, refresh_token, expires_in, user}) here.
    data,
  };
}

export async function fetchHealth(): Promise<unknown> {
  const r = await fetch(`${API}/api/health`);
  return r.json();
}

// --- Admin login (separate page at /handrika/login) ----------------------
// The admin signs in once with email + password; the server sets the
// session as an HttpOnly cookie, and the browser sends it automatically
// on every admin request (credentials: 'include') — in every tab,
// until it expires or the admin logs out. No token is stored, read or
// pasted anywhere in the frontend.

export async function adminLogout(): Promise<void> {
  await fetch(`${API}/api/admin/logout`, { method: 'POST', credentials: 'include' });
}

export async function adminLogin(email: string, password: string): Promise<{ email: string; expires_in: number }> {
  const r = await fetch(`${API}/api/admin/login`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin login failed (${r.status})`));
  return data as { email: string; expires_in: number };
}

export async function adminMe(): Promise<{ email: string | null; via: string }> {
  const r = await fetch(`${API}/api/admin/me`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin check failed (${r.status})`));
  return data as { email: string | null; via: string };
}

// --- Verification methods: email code ON/OFF + 4-digit PIN ON/OFF ---
export type AuthMethods = { email_verification_enabled: boolean; pin_enabled: boolean; google_login_enabled: boolean };

export async function fetchAuthMethods(): Promise<AuthMethods> {
  const r = await fetch(`${API}/api/auth/methods`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Auth methods request failed (${r.status})`));
  return data as AuthMethods;
}

export async function adminGetAuthMethods(): Promise<AuthMethods> {
  const r = await fetch(`${API}/api/admin/auth-methods`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Auth methods request failed (${r.status})`));
  return data as AuthMethods;
}

export async function adminUpdateAuthMethods(patch: Partial<AuthMethods>): Promise<AuthMethods> {
  const r = await fetch(`${API}/api/admin/auth-methods`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Auth methods update failed (${r.status})`));
  return data as AuthMethods;
}

// --- Admin (cookie session; server returns 401 when not signed in, 501 if unset) ---
export async function adminFetchPlans(): Promise<Plan[]> {
  const r = await fetch(`${API}/api/admin/plans`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin plans request failed (${r.status})`));
  return data as Plan[];
}

export async function adminUpdatePlan(slug: string, patch: Record<string, unknown>): Promise<Plan> {
  const r = await fetch(`${API}/api/admin/plans/${slug}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update failed (${r.status})`));
  return data as Plan;
}

export async function adminCreatePlan(body: Record<string, unknown>): Promise<Plan> {
  const r = await fetch(`${API}/api/admin/plans`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Create failed (${r.status})`));
  return data as Plan;
}

export async function adminDeletePlan(slug: string): Promise<Plan> {
  const r = await fetch(`${API}/api/admin/plans/${slug}`, {
    method: 'DELETE', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Delete failed (${r.status})`));
  return data as Plan;
}

export type AdminStorageUser = {
  email: string;
  plan_slug: string;
  plan_name: string;
  used_bytes: number;
  limit_bytes: number;
  percent_used: number;
  storage_full: boolean;
  project_count: number;
};

export type AdminStorageOverview = {
  total_used_bytes: number;
  total_limit_bytes: number;
  total_percent_used: number;
  user_count: number;
  storage_full_count: number;
  users: AdminStorageUser[];
  sweeper: { enabled: boolean; interval_hours: number };
  last_sweep: { at: string | null; ts: number | null; event: string; detail: string } | null;
};

export async function adminFetchStorageOverview(): Promise<AdminStorageOverview> {
  const r = await fetch(`${API}/api/admin/storage/overview`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Storage overview request failed (${r.status})`));
  return data as AdminStorageOverview;
}

export async function adminGetSmtp(): Promise<{ smtp_host: string; smtp_port: number; smtp_user: string; smtp_from: string; smtp_use_tls: boolean; smtp_configured: boolean }> {
  const r = await fetch(`${API}/api/admin/smtp`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `SMTP settings request failed (${r.status})`));
  return data as { smtp_host: string; smtp_port: number; smtp_user: string; smtp_from: string; smtp_use_tls: boolean; smtp_configured: boolean };
}

export async function adminUpdateSmtp(patch: Record<string, unknown>): Promise<unknown> {
  const r = await fetch(`${API}/api/admin/smtp`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `SMTP update failed (${r.status})`));
  return data;
}

// --- Projects: retention + delete anytime ---
export async function fetchProjects(): Promise<Project[]> {
  return (await authenticatedFetch('/api/projects')) as Project[];
}

export async function fetchProject(id: string): Promise<Project> {
  return (await authenticatedFetch(`/api/projects/${id}`)) as Project;
}

export async function updateProjectName(id: string, name: string): Promise<Project> {
  return (await authenticatedFetch(`/api/projects/${id}`, {
    method: 'PATCH',
    body: JSON.stringify({ name }),
  })) as Project;
}

export async function updateProjectRetention(id: string, retentionDays: number | null): Promise<Project> {
  return (await authenticatedFetch(`/api/projects/${id}/retention`, {
    method: 'PATCH',
    body: JSON.stringify({ retention_days: retentionDays }),
  })) as Project;
}

export async function deleteProject(id: string): Promise<string> {
  const data = (await authenticatedFetch(`/api/projects/${id}`, { method: 'DELETE' })) as { detail?: string };
  return String(data.detail ?? 'Project deleted.');
}

export async function validateClips(planSlug: string, requestedClips: number): Promise<{ ok: boolean; detail: string }> {
  // A 422 (too many clips for the plan) throws ApiError — the caller
  // shows its message; a 401 throws too, and the page redirects to login.
  const data = (await authenticatedFetch('/api/clips/validate', {
    method: 'POST',
    body: JSON.stringify({ plan_slug: planSlug, requested_clips: requestedClips }),
  })) as { detail?: string };
  return { ok: true, detail: String(data.detail ?? '') };
}

// --- Analysis: transcript + AI highlights (Phase 3) ---
export type AnalysisSegment = { start: number; end: number; text: string; words?: { start: number; end: number; word: string }[] };
export type HighlightClip = { start: number; end: number; title: string; reason?: string; score?: number | null; score_reason?: string; virality_score?: number | null; hook_score?: number | null; context_score?: number | null; engagement_score?: number | null; clamped?: boolean };
export type ProjectAnalysis = {
  language: string;
  language_probability: number;
  model: string;
  segments: AnalysisSegment[];
  text: string;
  highlights: HighlightClip[];
  selected: HighlightClip[];
  ai_status: 'configured' | 'not_configured' | 'fallback';
  ai_error?: string | null;
  max_clips: number;
  max_clip_sec?: number;
  recommended_max_clip_sec?: number;
  quality?: QualityInfo | null;
  recommended_reason?: string;
};

export async function analyzeProject(id: string): Promise<{ job: JobProgress; queue_position: number }> {
  return (await authenticatedFetch(`/api/projects/${id}/analyze`, { method: 'POST' })) as { job: JobProgress; queue_position: number };
}

export async function fetchAnalysis(id: string): Promise<ProjectAnalysis> {
  return (await authenticatedFetch(`/api/projects/${id}/analysis`)) as ProjectAnalysis;
}

export async function updateHighlights(id: string, selected: HighlightClip[]): Promise<{ selected: HighlightClip[]; max_clips: number }> {
  return (await authenticatedFetch(`/api/projects/${id}/highlights`, {
    method: 'PATCH',
    body: JSON.stringify({ selected }),
  })) as { selected: HighlightClip[]; max_clips: number };
}

export async function setClipDuration(id: string, max_clip_sec: number): Promise<{ project_id: string; max_clip_sec: number }> {
  return (await authenticatedFetch(`/api/projects/${id}/clip-duration`, {
    method: 'PATCH',
    body: JSON.stringify({ max_clip_sec }),
  })) as { project_id: string; max_clip_sec: number };
}

// Caption availability by plan (mirrors backend/app/render.py):
// Free — English only; Creator — EN/HI/TE; Studio Pro / Business — all.
export function captionAllowedForPlan(code: string, planSlug: string): boolean {
  const c = (code || '').trim().toLowerCase();
  if (planSlug === 'starter') return c === 'en';
  if (planSlug === 'creator') return c === 'en' || c === 'hi' || c === 'te';
  return true;
}

// --- Render: vertical MP4s + subtitles (Phase 4) ---
export type RenderedClip = {
  id: string;
  project_id: string;
  title: string;
  start: number;
  end: number;
  duration_sec: number;
  ratio: string;
  ratio_label: string;
  caption_code: string;
  width: number;
  height: number;
  size_bytes: number;
  has_audio: boolean;
  watermark_on: boolean;
  forensic_code: string;
  forensic_embedded: boolean;
  status: string;
  score?: number | null;
  score_reason?: string;
  virality_score?: number | null;
  hook_score?: number | null;
  context_score?: number | null;
  engagement_score?: number | null;
  caption_mode?: string;
  caption_fallback?: string;
  caption_language_fallback?: string | null;
  caption_style?: CaptionStyle | null;
  face_center_x?: number | null;
  face_found?: boolean;
  order?: number | null;
  trimmed?: boolean;
  trimmed_from?: { start: number; end: number } | null;
  /** Phase 2 clean: true when this clip is a cleaned copy of
   *  another clip (clean.original_clip_id); the original is kept
   *  so the user can undo back to it. */
  cleaned?: boolean;
  clean?: {
    original_clip_id?: string; seconds_removed?: number;
    original_seconds?: number; cleaned_seconds?: number;
    remove_silence?: boolean; remove_fillers?: boolean; strength?: string;
  } | null;
  video_url: string;
  srt_url: string;
  created_at: number;
};

export async function renderProject(
  id: string,
  body?: { ratio_id?: string; caption_code?: string; clip_titles?: string[] },
): Promise<{ job: JobProgress; queue_position: number; clips: HighlightClip[]; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo }> {
  const data = await authenticatedFetch(`/api/projects/${id}/render`, {
    method: 'POST',
    body: JSON.stringify(body ?? {}),
  });
  return data as { job: JobProgress; queue_position: number; clips: HighlightClip[]; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo };
}

export async function fetchClips(id: string): Promise<RenderedClip[]> {
  const data = (await authenticatedFetch(`/api/projects/${id}/clips`)) as { clips: RenderedClip[] };
  return data.clips ?? [];
}

// --- YouTube publishing (Opus-style) ---
// Publishing prefers the SIGNED-IN USER's own YouTube connection (their
// account, connected in Settings). The admin's own connected channel is
// the fallback when the admin is signed in. The server decides; the
// client sends the admin session cookie (credentials: 'include') when
// one is signed in on this browser.
export async function youtubePublishStatus(): Promise<{ connected: boolean; channel_title: string; client_configured: boolean }> {
  const r = await fetch(`${API}/api/publish/youtube/status`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error('Could not check YouTube status.');
  return data as { connected: boolean; channel_title: string; client_configured: boolean };
}

export type PublishJob = {
  id: string; user_id: string; project_id: string; clip_id: string;
  connection_id: string; platform: string; title: string; description: string;
  tags: string[]; privacy: string;
  status: 'queued' | 'uploading' | 'processing' | 'published' | 'failed' | 'scheduled' | 'cancelled';
  platform_video_id: string | null; platform_url: string | null;
  actual_privacy: string | null; forced_private: boolean;
  error_code: string | null; error_message: string | null;
  deferred_reason: string | null; next_attempt_at: string | null;
  attempts: number; last_error: string | null;
  scheduled_for: string | null; timezone: string; idempotency_key: string;
  page_id: string | null; commercial_content: boolean; music_consent: boolean;
  is_aigc: boolean; container_id?: string | null;
  created_at: string; updated_at: string;
};

export type PublishBody = {
  platform: string; title?: string; description?: string; privacy?: string;
  tags?: string[]; page_id?: string; commercial_content?: boolean;
  music_consent?: boolean; is_aigc?: boolean; idempotency_key?: string;
  scheduled_for?: string; timezone?: string;
};

export async function publishClip(
  clipId: string,
  body: PublishBody,
): Promise<{ job: PublishJob; deferred: boolean; platform: string; message?: string; youtube_audit_status?: string; instagram_review_status?: string; facebook_review_status?: string; tiktok_audit_status?: string }> {
  const { authHeaders } = await import('./auth');
  const headers: Record<string, string> = { 'Content-Type': 'application/json', ...authHeaders() };
  const r = await fetch(`${API}/api/clips/${clipId}/publish`, {
    method: 'POST',
    headers,
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Publish failed (${r.status})`));
  return data as { job: PublishJob; deferred: boolean; platform: string; message?: string };
}

export async function scheduleClip(
  clipId: string,
  body: PublishBody,
): Promise<{ job: PublishJob; deferred: boolean; platform: string; message?: string }> {
  const { authHeaders } = await import('./auth');
  const headers: Record<string, string> = { 'Content-Type': 'application/json', ...authHeaders() };
  const r = await fetch(`${API}/api/clips/${clipId}/schedule`, {
    method: 'POST',
    headers,
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Scheduling failed (${r.status})`));
  return data as { job: PublishJob; deferred: boolean; platform: string; message?: string };
}

export async function fetchMySchedule(): Promise<{
  scheduled: PublishJob[]; recent: PublishJob[]; scheduler_enabled: boolean;
  max_scheduled_posts: number | null; scheduled_count: number;
}> {
  const data = await authenticatedFetch('/api/schedule');
  return data as {
    scheduled: PublishJob[]; recent: PublishJob[]; scheduler_enabled: boolean;
    max_scheduled_posts: number | null; scheduled_count: number;
  };
}

export async function fetchScheduleWeek(start?: string, timezone?: string): Promise<{
  timezone: string; start: string; days: Array<{ date: string; jobs: PublishJob[] }>;
}> {
  const params = new URLSearchParams();
  if (start) params.set('start', start);
  if (timezone) params.set('timezone', timezone);
  const data = await authenticatedFetch(`/api/schedule/week?${params.toString()}`);
  return data as { timezone: string; start: string; days: Array<{ date: string; jobs: PublishJob[] }> };
}

export async function cancelPublishJob(jobId: string): Promise<PublishJob> {
  const data = await authenticatedFetch(`/api/publish/jobs/${jobId}/cancel`, { method: 'POST' });
  return (data as { job: PublishJob }).job;
}

export async function reschedulePublishJob(jobId: string, scheduledFor: string, timezone?: string): Promise<PublishJob> {
  const data = await authenticatedFetch(`/api/publish/jobs/${jobId}/reschedule`, {
    method: 'POST',
    body: JSON.stringify({ scheduled_for: scheduledFor, timezone: timezone ?? 'UTC' }),
  });
  return (data as { job: PublishJob }).job;
}

export type TikTokCreatorInfo = {
  creator_nickname: string; creator_username: string; creator_avatar_url: string;
  privacy_level_options: string[]; comment_disabled: boolean; duet_disabled: boolean;
  stitch_disabled: boolean; max_video_post_duration_sec: number;
};

export async function fetchTikTokCreatorInfo(): Promise<{ creator_info: TikTokCreatorInfo; audit_status: string }> {
  const data = await authenticatedFetch('/api/publish/tiktok/creator-info');
  return data as { creator_info: TikTokCreatorInfo; audit_status: string };
}

export async function publishClipToYoutube(
  clipId: string,
  body: { title?: string; description?: string; privacy?: string; tags?: string[] },
): Promise<{ job: PublishJob; deferred: boolean; youtube_audit_status: string; message?: string }> {
  const { authHeaders } = await import('./auth');
  const headers: Record<string, string> = { 'Content-Type': 'application/json', ...authHeaders() };
  const r = await fetch(`${API}/api/clips/${clipId}/publish/youtube`, {
    method: 'POST',
    headers,
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Publish failed (${r.status})`));
  return data as { job: PublishJob; deferred: boolean; youtube_audit_status: string; message?: string };
}

export async function fetchPublishJob(jobId: string): Promise<PublishJob> {
  const data = await authenticatedFetch(`/api/publish/jobs/${jobId}`);
  return (data as { job: PublishJob }).job;
}

export async function listPublishJobs(): Promise<PublishJob[]> {
  const data = await authenticatedFetch('/api/publish/jobs');
  return ((data as { jobs: PublishJob[] }).jobs ?? []);
}

export async function fetchClipPublishJobs(clipId: string): Promise<{
  clip_id: string; jobs: PublishJob[]; youtube_audit_status: string;
  youtube_auto_post_enabled: boolean; plan_auto_post_enabled: boolean | null;
  quota_used_today: number; quota_budget: number; quota_reset_at: string;
  instagram_review_status: string; facebook_review_status: string; tiktok_audit_status: string;
  instagram_auto_post_enabled: boolean; facebook_auto_post_enabled: boolean; tiktok_auto_post_enabled: boolean;
  scheduler_enabled: boolean; plan_scheduler_enabled: boolean | null;
  max_scheduled_posts: number | null; scheduled_count: number;
  budgets: Record<string, { posts_today: number; budget: number }>;
}> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/publish-jobs`);
  return data as {
    clip_id: string; jobs: PublishJob[]; youtube_audit_status: string;
    youtube_auto_post_enabled: boolean; plan_auto_post_enabled: boolean | null;
    quota_used_today: number; quota_budget: number; quota_reset_at: string;
    instagram_review_status: string; facebook_review_status: string; tiktok_audit_status: string;
    instagram_auto_post_enabled: boolean; facebook_auto_post_enabled: boolean; tiktok_auto_post_enabled: boolean;
    scheduler_enabled: boolean; plan_scheduler_enabled: boolean | null;
    max_scheduled_posts: number | null; scheduled_count: number;
    budgets: Record<string, { posts_today: number; budget: number }>;
  };
}

export async function retryPublishJob(jobId: string): Promise<PublishJob> {
  const data = await authenticatedFetch(`/api/publish/jobs/${jobId}/retry`, { method: 'POST' });
  return (data as { job: PublishJob }).job;
}

// --- Phase 2: filler-word + silence removal (per-clip clean-up) ---------
// Detection is server-side (FFmpeg silencedetect + word timestamps
// from faster-whisper). Cleaning renders a NEW clip; the original is
// kept so the user can undo. It never re-transcribes and never
// charges processing minutes.
export type CleanPreview = {
  clip_id: string; language: string; filler_beta: boolean;
  original_seconds: number; silence_seconds: number; filler_seconds: number;
  removed_seconds: number; cleaned_seconds: number; removed_share: number;
  capped: boolean; skipped_seconds: number; warnings: string[]; strength: string;
};

export type CleanBody = { remove_silence: boolean; remove_fillers: boolean; strength: string };

export async function previewClipClean(clipId: string, body: CleanBody): Promise<CleanPreview> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/clean/preview`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return data as CleanPreview;
}

export async function cleanClip(
  clipId: string,
  body: CleanBody,
): Promise<{ job: JobProgress; queue_position: number; clip: RenderedClip }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/clean`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return data as { job: JobProgress; queue_position: number; clip: RenderedClip };
}

export async function undoClipClean(clipId: string): Promise<{ undone: boolean; original_clip: RenderedClip }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/clean/undo`, { method: 'POST' });
  return data as { undone: boolean; original_clip: RenderedClip };
}

// --- Phase 2 admin: filler words, publish settings, connections ---------
export type PublishSettings = {
  youtube_audit_status: 'pending' | 'approved';
  youtube_daily_quota_units: number;
  youtube_max_uploads_per_user_per_day: number;
  youtube_auto_post_enabled: boolean;
  silence_threshold_db: number;
  silence_min_seconds: number;
  silence_padding_seconds: number;
  max_remove_share: number;
  min_clip_seconds: number;
  // Phase 3 — per-platform review/audit status, kill switches, budgets.
  instagram_review_status: 'pending' | 'approved';
  facebook_review_status: 'pending' | 'approved';
  tiktok_audit_status: 'pending' | 'approved';
  instagram_auto_post_enabled: boolean;
  facebook_auto_post_enabled: boolean;
  tiktok_auto_post_enabled: boolean;
  instagram_daily_budget_posts: number;
  facebook_daily_budget_posts: number;
  tiktok_daily_budget_posts: number;
  instagram_max_uploads_per_user_per_day: number;
  facebook_max_uploads_per_user_per_day: number;
  tiktok_max_uploads_per_user_per_day: number;
  scheduler_enabled: boolean;
  signed_url_ttl_minutes: number;
  max_scheduled_posts_default: number;
};

export async function fetchFillerWords(): Promise<{ words: Record<string, string[]>; beta: Record<string, boolean> }> {
  const r = await fetch(`${API}/api/admin/filler-words`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Filler words request failed (${r.status})`);
  return data as { words: Record<string, string[]>; beta: Record<string, boolean> };
}

export async function adminSetFillerWords(language: string, words: string[]): Promise<{ language: string; words: string[] }> {
  const r = await fetch(`${API}/api/admin/filler-words/${encodeURIComponent(language)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ words }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Filler words update failed (${r.status})`);
  return data as { language: string; words: string[] };
}

export async function fetchPublishSettings(): Promise<PublishSettings> {
  const r = await fetch(`${API}/api/admin/publish-settings`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Publish settings request failed (${r.status})`);
  return (data as { settings: PublishSettings }).settings;
}

export async function adminSetPublishSettings(patch: Partial<PublishSettings>): Promise<PublishSettings> {
  const r = await fetch(`${API}/api/admin/publish-settings`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Publish settings update failed (${r.status})`);
  return (data as { settings: PublishSettings }).settings;
}

export type AdminConnections = {
  connections: { total_users: number; youtube: number; instagram: number; facebook: number; tiktok: number };
  jobs_by_status: Record<string, number>;
  jobs_by_platform: Record<string, Record<string, number>>;
  failures: Array<{
    id: string; user_id: string; clip_id: string; platform: string; title: string;
    error_code: string | null; error_message: string | null;
    attempts: number; created_at: string; updated_at: string;
  }>;
  quota: { platform: string; date: string; units_used: number; budget: number; unit_cost: number; reset_at: string };
  quotas: Record<string, { platform: string; date: string; units_used?: number; posts_today?: number; budget: number; unit_cost?: number; reset_at: string }>;
  settings: PublishSettings;
  meta_configured: boolean;
  tiktok_configured: boolean;
};

export async function fetchAdminConnections(): Promise<AdminConnections> {
  const r = await fetch(`${API}/api/admin/connections`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Connected accounts request failed (${r.status})`);
  return data as AdminConnections;
}

// --- Per-user connected accounts ---
// Each user connects THEIR OWN YouTube / Instagram / Facebook / TikTok
// account. The connection is only ever used to upload clips the user
// chooses when they press Publish. Tokens are never returned by the API.
export type ConnectionInfo = {
  provider: string;
  label: string;
  status: 'connected' | 'not_connected' | 'needs_setup';
  account_name: string;
  connected_at: number | null;
  setup_note: string;
};

export async function fetchConnections(): Promise<ConnectionInfo[]> {
  const data = await authenticatedFetch('/api/connections');
  return (data as { connections: ConnectionInfo[] }).connections ?? [];
}

export async function youtubeAuthUrl(): Promise<string> {
  const data = await authenticatedFetch('/api/connections/youtube/auth-url');
  return String((data as { auth_url: string }).auth_url ?? '');
}

export async function youtubeExchange(code: string): Promise<{ connected: boolean; channel_title: string }> {
  const data = await authenticatedFetch('/api/connections/youtube/exchange', {
    method: 'POST',
    body: JSON.stringify({ code }),
  });
  return data as { connected: boolean; channel_title: string };
}

export async function disconnectConnection(provider: string): Promise<void> {
  await authenticatedFetch(`/api/connections/${provider}`, { method: 'DELETE' });
}

// --- Phase 3: Meta (Instagram/Facebook) connections -----------------------
// Facebook Login covers both: the user signs in with Facebook, picks a
// Page, and Instagram resolves its professional account from that Page.
// Page tokens never leave the server — only id, name and whether the
// Page has a linked Instagram account are returned.
export type MetaPage = { id: string; name: string; has_instagram: boolean };

export async function metaAuthUrl(provider: 'instagram' | 'facebook'): Promise<{ auth_url: string; redirect_uri: string; state: string; provider: string }> {
  const data = await authenticatedFetch(`/api/connections/meta/auth-url?provider=${provider}`);
  return data as { auth_url: string; redirect_uri: string; state: string; provider: string };
}

export async function metaExchange(code: string, provider: 'instagram' | 'facebook', redirectUri: string, state: string): Promise<{ provider: string; pages: MetaPage[]; message: string }> {
  const data = await authenticatedFetch('/api/connections/meta/exchange', {
    method: 'POST',
    body: JSON.stringify({ code, provider, redirect_uri: redirectUri, state }),
  });
  return data as { provider: string; pages: MetaPage[]; message: string };
}

export async function metaSelectPage(pageId: string): Promise<{ connected: boolean; provider: string; account_name?: string; page_name?: string }> {
  const data = await authenticatedFetch('/api/connections/meta/select-page', {
    method: 'POST',
    body: JSON.stringify({ page_id: pageId }),
  });
  return data as { connected: boolean; provider: string; account_name?: string; page_name?: string };
}

export async function metaPages(provider: 'instagram' | 'facebook'): Promise<MetaPage[]> {
  const data = await authenticatedFetch(`/api/connections/${provider}/pages`);
  return ((data as { pages: MetaPage[] }).pages ?? []);
}

export async function adminSetMetaClient(appId: string, appSecret: string): Promise<{ configured: boolean }> {
  const r = await fetch(`${API}/api/admin/publish/meta/client`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ app_id: appId, app_secret: appSecret }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Meta app save failed (${r.status})`);
  return data as { configured: boolean };
}

export async function adminMetaStatus(): Promise<{ configured: boolean }> {
  const r = await fetch(`${API}/api/admin/publish/meta/status`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Meta status request failed (${r.status})`);
  return data as { configured: boolean };
}

// --- AI highlight settings (admin) ---
export type AiSettings = { configured: boolean; openrouter_configured: boolean; custom_providers: number; model: string };

export async function fetchAiSettings(): Promise<AiSettings> {
  const r = await fetch(`${API}/api/admin/ai`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load AI settings (${r.status})`));
  return data as AiSettings;
}

export async function adminUpdateAi(body: { api_key?: string; openrouter_api_key?: string }): Promise<{ detail: string; configured: boolean }> {
  const r = await fetch(`${API}/api/admin/ai`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save the AI key (${r.status})`));
  return data as { detail: string; configured: boolean };
}

// --- Custom AI providers (admin-managed, OpenAI-compatible) ---
export type CustomAiProvider = {
  id: string; name: string; base_url: string; endpoint_url: string; model: string;
  enabled: boolean; priority: number; key_set: boolean;
  created_at: number; updated_at: number;
  last_tested_at: number | null; last_test_ok: boolean | null; last_test_error: string | null;
};

export type CustomAiProviderInput = { name: string; base_url: string; model: string; api_key: string; enabled?: boolean };

async function customAiRequest(path: string, method: string, body?: unknown): Promise<Record<string, unknown>> {
  const r = await fetch(`${API}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({})) as Record<string, unknown>;
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Request failed (${r.status})`));
  return data;
}

export async function fetchCustomAiProviders(): Promise<CustomAiProvider[]> {
  const data = await customAiRequest('/api/admin/ai/custom', 'GET');
  return (data.providers ?? []) as CustomAiProvider[];
}

export async function addCustomAiProvider(body: CustomAiProviderInput): Promise<CustomAiProvider> {
  const data = await customAiRequest('/api/admin/ai/custom', 'POST', body);
  return data.provider as CustomAiProvider;
}

export async function updateCustomAiProvider(id: string, body: Partial<CustomAiProviderInput>): Promise<CustomAiProvider> {
  const data = await customAiRequest(`/api/admin/ai/custom/${id}`, 'PATCH', body);
  return data.provider as CustomAiProvider;
}

export async function deleteCustomAiProvider(id: string): Promise<void> {
  await customAiRequest(`/api/admin/ai/custom/${id}`, 'DELETE');
}

export async function reorderCustomAiProviders(ids: string[]): Promise<CustomAiProvider[]> {
  const data = await customAiRequest('/api/admin/ai/custom/reorder', 'POST', { ids });
  return (data.providers ?? []) as CustomAiProvider[];
}

export async function testCustomAiProvider(id: string): Promise<{ ok: boolean; detail: string; status_code: number | null }> {
  const data = await customAiRequest(`/api/admin/ai/custom/${id}/test`, 'POST', {});
  return data as unknown as { ok: boolean; detail: string; status_code: number | null };
}

// --- Cloudflare Turnstile bot protection (admin) ---
export type TurnstileSettings = { configured: boolean; enabled: boolean; site_key_set: boolean; secret_set: boolean };

/** Public site key for the login/register widget — null when
 *  Turnstile is not configured, in which case no widget renders. */
export async function fetchTurnstileSiteKey(): Promise<string | null> {
  const r = await fetch(`${API}/api/auth/turnstile/site-key`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) return null;
  const key = (data as { site_key?: unknown }).site_key;
  return typeof key === 'string' && key ? key : null;
}

export async function fetchTurnstileSettings(): Promise<TurnstileSettings> {
  const r = await fetch(`${API}/api/admin/security/turnstile`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load Turnstile settings (${r.status})`));
  return data as TurnstileSettings;
}

export async function adminUpdateTurnstile(body: { site_key?: string; secret_key?: string; enabled?: boolean }): Promise<{ detail: string; configured: boolean; enabled: boolean }> {
  const r = await fetch(`${API}/api/admin/security/turnstile`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save the Turnstile keys (${r.status})`));
  return data as { detail: string; configured: boolean; enabled: boolean };
}

// --- Out-of-band webhook alerts (admin) ---
export type AlertsSettings = { configured: boolean; enabled: boolean; url_hint: string | null };
export type AlertsTestResult = { delivered: boolean; status: number | null; detail: string };

/** Webhook alert settings — the URL itself is never returned, only
 *  configured/enabled and a host-only hint. */
export async function fetchAlertsSettings(): Promise<AlertsSettings> {
  const r = await fetch(`${API}/api/admin/alerts`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load webhook alert settings (${r.status})`));
  return data as AlertsSettings;
}

export async function adminUpdateAlerts(body: { webhook_url?: string; enabled?: boolean }): Promise<{ detail: string; configured: boolean; enabled: boolean; url_hint: string | null }> {
  const r = await fetch(`${API}/api/admin/alerts`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save the webhook URL (${r.status})`));
  return data as { detail: string; configured: boolean; enabled: boolean; url_hint: string | null };
}

/** Send ONE test ping and report the honest delivery status. A 409
 *  means no webhook URL is configured (or alerts are off). */
export async function adminTestAlerts(): Promise<AlertsTestResult> {
  const r = await fetch(`${API}/api/admin/alerts/test`, {
    method: 'POST',
    credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Test ping failed (${r.status})`));
  return data as AlertsTestResult;
}

// --- Footer social links (admin-set) ---
export type SocialLinks = { youtube: string; instagram: string; twitter: string; facebook: string };

export async function fetchSocialLinks(): Promise<SocialLinks> {
  const r = await fetch(`${API}/api/social-links`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) return { youtube: '', instagram: '', twitter: '', facebook: '' };
  return (data as { links: SocialLinks }).links ?? { youtube: '', instagram: '', twitter: '', facebook: '' };
}

export async function adminUpdateSocialLinks(
  links: Partial<SocialLinks>,
): Promise<SocialLinks> {
  const r = await fetch(`${API}/api/admin/social-links`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(links),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Save failed (${r.status})`));
  return (data as { links: SocialLinks }).links;
}

// --- Admin-managed custom pages ---
export type CustomPage = { slug: string; title: string; content: string; visible: boolean; created_at: string; updated_at: string };
export type CustomPageSummary = { slug: string; title: string };

export async function fetchCustomPages(): Promise<CustomPageSummary[]> {
  const r = await fetch(`${API}/api/pages`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) return [];
  return ((data as { pages?: CustomPageSummary[] }).pages ?? []) as CustomPageSummary[];
}

export async function fetchCustomPage(slug: string): Promise<CustomPage> {
  const r = await fetch(`${API}/api/pages/${encodeURIComponent(slug)}`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Page not found (${r.status})`));
  return data as CustomPage;
}

export async function adminListPages(): Promise<CustomPage[]> {
  const r = await fetch(`${API}/api/admin/pages`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load pages (${r.status})`));
  return ((data as { pages?: CustomPage[] }).pages ?? []) as CustomPage[];
}

export async function adminCreatePage(body: { slug: string; title: string; content: string; visible?: boolean }): Promise<CustomPage> {
  const r = await fetch(`${API}/api/admin/pages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Create failed (${r.status})`));
  return data as CustomPage;
}

export async function adminUpdatePage(slug: string, body: { title?: string; content?: string; visible?: boolean }): Promise<CustomPage> {
  const r = await fetch(`${API}/api/admin/pages/${encodeURIComponent(slug)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Save failed (${r.status})`));
  return data as CustomPage;
}

export async function adminDeletePage(slug: string): Promise<void> {
  const r = await fetch(`${API}/api/admin/pages/${encodeURIComponent(slug)}`, {
    method: 'DELETE',
    credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Delete failed (${r.status})`));
}

// --- Anti-cheat (admin) ---
export type AnticheatEvent = { ts: number; rule: string; identity: string; detail: string };
export type AnticheatFlag = { identity: string; score: number; flags: string[]; blocked_until: number | null };
export type AnticheatBlock = { identity: string; score: number; blocked_until: number; blocked_until_iso: string };
export type AnticheatSummary = {
  auto_ban_after_blocks?: number;
  totals: { events_total: number; events_today: number; flagged: number; active_blocks: number };
  flagged: AnticheatFlag[];
  active_blocks: AnticheatBlock[];
  recent_events: AnticheatEvent[];
};

export async function fetchAnticheatSettings(): Promise<{ auto_ban_after_blocks: number; min: number; max: number }> {
  const r = await fetch(`${API}/api/admin/anticheat/settings`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load anti-cheat settings (${r.status})`));
  return data as { auto_ban_after_blocks: number; min: number; max: number };
}

export async function adminUpdateAnticheatSettings(autoBanAfterBlocks: number): Promise<{ auto_ban_after_blocks: number }> {
  const r = await fetch(`${API}/api/admin/anticheat/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ auto_ban_after_blocks: autoBanAfterBlocks }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save anti-cheat settings (${r.status})`));
  return data as { auto_ban_after_blocks: number };
}

export async function fetchAnticheat(): Promise<AnticheatSummary> {
  const r = await fetch(`${API}/api/admin/anticheat`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load anti-cheat (${r.status})`));
  return data as AnticheatSummary;
}

export async function fetchAnticheatEvents(limit = 50): Promise<AnticheatEvent[]> {
  const r = await fetch(`${API}/api/admin/anticheat/events?limit=${limit}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load events (${r.status})`));
  return ((data as { events?: AnticheatEvent[] }).events ?? []) as AnticheatEvent[];
}

export async function adminUnblockIdentity(identity: string): Promise<string> {
  const r = await fetch(`${API}/api/admin/anticheat/unblock`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ identity }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Unblock failed (${r.status})`));
  return String((data as { detail?: string }).detail ?? 'Unblocked.');
}

// --- Instagram + Facebook publishing (Opus-style) ---
// Same admin rule as YouTube: publishing posts to the user's public
// accounts, so the call sends the admin session cookie
// (credentials: 'include') when one is signed in on this browser,
// and fails honestly otherwise.
export type InstagramAccount = { user_fbid: string; username: string; is_professional: boolean };

export async function instagramAccounts(): Promise<{ connected: boolean; accounts: InstagramAccount[] }> {
  const r = await fetch(`${API}/api/publish/instagram/accounts`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error('Could not check Instagram accounts.');
  return data as { connected: boolean; accounts: InstagramAccount[] };
}

export async function publishClipToInstagram(
  clipId: string,
  body: { account_id: string; caption?: string },
): Promise<{ ok: boolean; url: string; username: string; post_id: string }> {
  const r = await fetch(`${API}/api/clips/${clipId}/publish/instagram`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Publish failed (${r.status})`));
  return data as { ok: boolean; url: string; username: string; post_id: string };
}

export async function facebookStatus(): Promise<{ connected: boolean; name: string; pages: { id: string; name: string }[] }> {
  const r = await fetch(`${API}/api/publish/facebook/status`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error('Could not check Facebook status.');
  return data as { connected: boolean; name: string; pages: { id: string; name: string }[] };
}

export async function publishClipToFacebook(
  clipId: string,
  body: { destination: string; caption?: string },
): Promise<{ ok: boolean; url: string; post_id: string; state: string; destination: string; processing: boolean }> {
  const r = await fetch(`${API}/api/clips/${clipId}/publish/facebook`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Publish failed (${r.status})`));
  return data as { ok: boolean; url: string; post_id: string; state: string; destination: string; processing: boolean };
}

// --- TikTok publishing (Opus-style) ---
// Direct Post to the connected TikTok account. Default privacy is
// SELF_ONLY ("Only me") — the app never publishes publicly without
// the user picking it. The status is "published" only when TikTok
// says the post is complete; "processing" means the upload is still
// on TikTok's servers.
export type TiktokStatus = { connected: boolean; client_configured: boolean; account_name: string };

export async function tiktokStatus(): Promise<TiktokStatus> {
  const r = await fetch(`${API}/api/publish/tiktok/status`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error('Could not check TikTok status.');
  return data as TiktokStatus;
}

export async function publishClipToTiktok(
  clipId: string,
  body: { title?: string; privacy?: string },
): Promise<{ publish_id: string; status: string; post_id: string; url: string; title: string; privacy: string }> {
  const r = await fetch(`${API}/api/clips/${clipId}/publish/tiktok`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Publish failed (${r.status})`));
  return data as { publish_id: string; status: string; post_id: string; url: string; title: string; privacy: string };
}

export async function adminSetTiktokClient(body: { client_key: string; client_secret: string }): Promise<{ client_key: string }> {
  const r = await fetch(`${API}/api/admin/publish/tiktok/client`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save the TikTok client (${r.status})`));
  return data as { client_key: string };
}

export async function tiktokAuthUrl(): Promise<string> {
  const r = await fetch(`${API}/api/publish/tiktok/auth-url`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not get the TikTok sign-in link (${r.status})`));
  return String((data as { auth_url: string }).auth_url ?? '');
}

export async function tiktokExchange(code: string): Promise<{ connected: boolean; account_name: string }> {
  const r = await fetch(`${API}/api/publish/tiktok/exchange`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ code }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `TikTok sign-in failed (${r.status})`));
  return data as { connected: boolean; account_name: string };
}

/** Per-user TikTok connect (this user's own TikTok account, not the
 *  admin's). Same code-paste flow as YouTube: the user opens the
 *  TikTok sign-in link, signs in, and pastes the code back. */
export async function myTiktokAuthUrl(): Promise<string> {
  const data = await authenticatedFetch('/api/connections/tiktok/auth-url');
  return String((data as { auth_url: string }).auth_url ?? '');
}

export async function myTiktokExchange(code: string): Promise<{ connected: boolean; account_name: string }> {
  const data = await authenticatedFetch('/api/connections/tiktok/exchange', {
    method: 'POST',
    body: JSON.stringify({ code }),
  });
  return data as { connected: boolean; account_name: string };
}

// --- Clip editor + download centre (Phase 5) ---
export async function trimClip(
  clipId: string,
  body: { start: number; end: number },
): Promise<{ job: JobProgress; queue_position: number; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/trim`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return data as { job: JobProgress; queue_position: number; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo };
}

// --- Virality score + animated word-highlight captions -------------------
export type CaptionStyle = {
  max_words_per_line: number;
  font_size: number;
  text_color: string;
  highlight_color: string;
  outline: number;
  shadow: number;
  background_box: boolean;
  position: 'bottom' | 'top';
  animation: 'none' | 'word_highlight';
};

export type CaptionLineWord = { start: number; end: number; word: string };
export type CaptionLine = { start: number; end: number; text: string; words: CaptionLineWord[] };

export async function fetchCaptionStyle(): Promise<CaptionStyle & { word_captions_enabled: boolean; virality_enabled: boolean }> {
  return (await fetch(`${API}/api/caption-style`, { cache: 'no-store' }).then(async (r) => {
    if (!r.ok) throw new Error(`Caption style request failed: ${r.status}`);
    return r.json();
  })) as CaptionStyle & { word_captions_enabled: boolean; virality_enabled: boolean };
}

export async function fetchViralityWeights(): Promise<{ hook: number; context: number; engagement: number }> {
  const r = await fetch(`${API}/api/virality/weights`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Virality weights request failed: ${r.status}`);
  return ((await r.json()) as { weights: { hook: number; context: number; engagement: number } }).weights;
}

export async function adminSetViralityWeights(weights: { hook: number; context: number; engagement: number }): Promise<{ hook: number; context: number; engagement: number }> {
  const r = await fetch(`${API}/api/admin/virality/weights`, {
    method: 'PATCH', credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(weights),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({ detail: 'Save failed.' }))).detail || 'Save failed.');
  return ((await r.json()) as { weights: { hook: number; context: number; engagement: number } }).weights;
}

export async function adminSetCaptionStyle(style: Partial<CaptionStyle>): Promise<CaptionStyle> {
  const r = await fetch(`${API}/api/admin/caption-style`, {
    method: 'PATCH', credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(style),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({ detail: 'Save failed.' }))).detail || 'Save failed.');
  return (await r.json()) as CaptionStyle;
}

export type JobTimingStage = {
  stage: string; seconds: number; cpu_seconds?: number; rss_mb?: number | null;
  model?: string; language?: string; source?: string; clip_id?: string;
  title?: string; resolution?: string; clip_length_sec?: number;
  highlights?: number; backend?: string; size_mb?: number;
};

export type JobTiming = {
  job_id: string; kind?: string | null; project_id?: string | null;
  user_email?: string | null; video_name?: string | null; status: string;
  video_minutes?: number | null; started_at?: number; finished_at?: number | null;
  stages: JobTimingStage[]; total_server_seconds?: number | null;
  server_seconds_per_video_minute?: number | null; cpu_seconds?: number | null;
  avg_cpu_percent?: number | null; peak_rss_mb?: number | null;
  transcription_model?: string | null; language?: string | null;
};

export type CostTestSettings = {
  monthly_server_cost: number; monthly_ai_cost: number; cost_currency: string;
  server_cores: number; usable_percent: number;
};

export type CostTestPlan = {
  slug: string; name: string; price_per_minute: number | null;
  threshold: number | null; status: 'green' | 'red' | 'free' | 'no_price' | 'unknown';
};

export type CostTestSummary = {
  jobs_measured: number; projects_measured: number; video_minutes_measured: number;
  avg_server_seconds_per_video_minute: number | null;
  by_model: { model: string; jobs: number; video_minutes: number; avg_server_seconds_per_video_minute: number | null }[];
  avg_cpu_percent: number | null; avg_peak_rss_mb: number | null;
  settings: CostTestSettings; server_cores: number; monthly_server_seconds: number;
  monthly_capacity_video_minutes: number | null; monthly_total_cost: number;
  cost_per_processing_minute: number | null; cost_currency: string;
  plans: CostTestPlan[]; recent_jobs: JobTiming[];
};

export async function fetchCostTest(): Promise<CostTestSummary> {
  const r = await fetch(`${API}/api/admin/cost-test`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load the cost test (${r.status})`));
  return data as CostTestSummary;
}

export async function adminSetCostTestSettings(settings: Partial<CostTestSettings>): Promise<CostTestSettings> {
  const r = await fetch(`${API}/api/admin/cost-test/settings`, {
    method: 'PATCH', credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? 'Save failed.'));
  return (data as { settings: CostTestSettings }).settings;
}

export async function fetchCaptionLines(clipId: string): Promise<{ lines: CaptionLine[]; style: CaptionStyle; caption_mode: string; caption_fallback: string; word_captions_enabled: boolean }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/caption-lines`)) as { lines: CaptionLine[]; style: CaptionStyle; caption_mode: string; caption_fallback: string; word_captions_enabled: boolean };
}

export async function saveCaptionLines(clipId: string, lines: CaptionLine[]): Promise<{ lines: CaptionLine[] }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/caption-lines`, {
    method: 'PUT',
    body: JSON.stringify({ lines }),
  })) as { lines: CaptionLine[] };
}

export async function restyleClip(
  clipId: string,
  style: Partial<CaptionStyle>,
): Promise<{ job: JobProgress; queue_position: number; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/restyle`, {
    method: 'POST',
    body: JSON.stringify({ style }),
  });
  return data as { job: JobProgress; queue_position: number; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo };
}

export async function reorderClips(id: string, clipIds: string[]): Promise<RenderedClip[]> {
  const data = (await authenticatedFetch(`/api/projects/${id}/clips/order`, {
    method: 'PATCH',
    body: JSON.stringify({ clip_ids: clipIds }),
  })) as { clips: RenderedClip[] };
  return data.clips ?? [];
}

export async function fetchMediaBlob(path: string): Promise<string> {
  const { authHeaders, refreshSession } = await import('./auth');
  let r = await fetch(`${API}${path}`, { headers: authHeaders() });
  if (r.status === 401 && (await refreshSession())) {
    r = await fetch(`${API}${path}`, { headers: authHeaders() });
  }
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw new Error(String((data as { detail?: string }).detail ?? `Download failed (${r.status})`));
  }
  return URL.createObjectURL(await r.blob());
}

export async function downloadWithAuth(path: string, filename: string): Promise<void> {
  const url = await fetchMediaBlob(path);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export function downloadAllUrl(id: string): string {
  return `${API}/api/projects/${id}/download-all`;
}

// --- Clip combiner: join rendered clips into ONE video ---
export type CombinedVideo = {
  id: string;
  project_id: string;
  title: string;
  clip_ids: string[];
  clip_titles: string[];
  status: string;
  duration_sec: number;
  width: number;
  height: number;
  size_bytes: number;
  has_audio: boolean;
  video_url: string;
  srt_url: string;
  created_at: string;
};

export async function combineClips(
  id: string,
  body: { clip_ids: string[]; title?: string },
): Promise<{ job: JobProgress; queue_position: number; clips: RenderedClip[]; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo }> {
  const data = await authenticatedFetch(`/api/projects/${id}/combine`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return data as { job: JobProgress; queue_position: number; clips: RenderedClip[]; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo };
}

export async function fetchCombined(id: string): Promise<CombinedVideo[]> {
  const data = (await authenticatedFetch(`/api/projects/${id}/combined`)) as { combined: CombinedVideo[] };
  return data.combined ?? [];
}

// --- Refer and Earn ---------------------------------------------------------
export type MyReferrals = {
  email: string; code: string; link: string; code_disabled: boolean;
  count: number; max_referrals: number; remaining: number;
  earned_credits: number; earned_minutes: number;
  balance_credits: number; balance_minutes: number;
  settings: { referrer_reward_credits: number; referrer_reward_minutes: number; referee_reward_credits: number; referee_reward_minutes: number; upgrade_bonus_credits: number; reward_on: string };
  referrals: { id: string; referee_email_masked: string; status: string; created_at: number; rewarded_at: number | null }[];
};

export type ReferralSettings = {
  max_referrals_per_user: number; referrer_reward_minutes: number; referrer_reward_credits: number;
  referee_reward_minutes: number; referee_reward_credits: number; reward_on: string; upgrade_bonus_credits: number;
};

/** Signed-in user's referrals. Identity comes from the Bearer
 *  token — no email argument (the server reads it from Supabase). */
export async function fetchMyReferrals(): Promise<MyReferrals> {
  return (await authenticatedFetch('/api/referrals/me')) as MyReferrals;
}

export async function applyReferral(code: string): Promise<string> {
  const data = (await authenticatedFetch('/api/referrals/apply', {
    method: 'POST',
    body: JSON.stringify({ code, device_id: (await import('./device')).getDeviceId() }),
  })) as { detail?: string };
  return String(data.detail ?? 'Referral recorded.');
}

/** Public referral rewards (no sign-in) — the register page shows
 *  the live numbers next to a ?ref=CODE link. */
export type PublicReferralInfo = {
  referrer_reward_credits: number; referrer_reward_minutes: number;
  referee_reward_credits: number; referee_reward_minutes: number;
  upgrade_bonus_credits: number; max_referrals_per_user: number; reward_on: string;
};

export async function fetchPublicReferralInfo(): Promise<PublicReferralInfo> {
  const r = await fetch(`${API}/api/referrals/public`);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Referral info failed (${r.status})`));
  return data as PublicReferralInfo;
}

export async function adminFetchReferrals(): Promise<{ settings: ReferralSettings; users: { email: string; code: string; disabled: boolean; count: number; earned_credits: number; earned_minutes: number }[]; records: { id: string; referrer_email: string; referee_email: string; code: string; status: string; created_at: number; rewarded_at: number | null; upgrade_bonus_paid: boolean }[] }> {
  const r = await fetch(`${API}/api/admin/referrals`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin referrals request failed (${r.status})`));
  return data as never;
}

export async function adminUpdateReferrals(patch: Record<string, unknown>): Promise<ReferralSettings> {
  const r = await fetch(`${API}/api/admin/referrals`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update failed (${r.status})`));
  return data as ReferralSettings;
}

export async function adminSetReferralCode(code: string, disabled: boolean): Promise<string> {
  const r = await fetch(`${API}/api/admin/referrals/${disabled ? 'disable' : 'enable'}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ code }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Action failed (${r.status})`));
  return String((data as { detail?: string }).detail ?? 'Done.');
}

// --- Single device, single account -------------------------------------------
export type MyDevices = {
  email: string;
  devices: { device_id: string; user_email: string; user_agent_hash: string; bound_at: number }[];
  unbind_requests: { id: string; user_email: string; device_id: string; reason: string; status: string; created_at: number }[];
};

export async function fetchMyDevices(): Promise<MyDevices> {
  return (await authenticatedFetch('/api/devices/me')) as MyDevices;
}

export async function requestDeviceUnbind(deviceId: string, reason: string): Promise<string> {
  const data = (await authenticatedFetch('/api/devices/request-unbind', {
    method: 'POST',
    body: JSON.stringify({ device_id: deviceId, reason }),
  })) as { detail?: string };
  return String(data.detail ?? 'Request sent.');
}

export async function adminFetchDevices(): Promise<{ bindings: { device_id: string; user_email: string; user_agent_hash: string; bound_at: number }[]; pending_unbind_requests: MyDevices['unbind_requests']; all_unbind_requests: MyDevices['unbind_requests']; audit_tail: { event: string; device_id: string | null; email: string | null; detail: string; at: number }[] }> {
  const r = await fetch(`${API}/api/admin/devices`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin devices request failed (${r.status})`));
  return data as never;
}

export async function adminUnbindDevice(userId: string): Promise<string> {
  const r = await fetch(`${API}/api/admin/devices/${encodeURIComponent(userId)}/unbind`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Unbind failed (${r.status})`));
  return String((data as { detail?: string }).detail ?? 'Unbound.');
}

// --- Captions: multi-language (admin adds languages) ------------------------
export type CaptionLanguage = {
  code: string; name: string; native_name: string; direction: 'ltr' | 'rtl';
  font_family: string; font_file: string; is_active: boolean; is_default: boolean;
  supports_transcription: boolean; supports_translation: boolean;
};

export type CaptionTrack = {
  id: string; clip_id: string; language: string; language_name: string;
  font_family: string; font_file: string; direction: string; text: string; created_at: number;
};

export async function fetchCaptionLanguages(): Promise<CaptionLanguage[]> {
  const r = await fetch(`${API}/api/captions/languages`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Caption languages request failed (${r.status})`));
  return data as CaptionLanguage[];
}

export async function adminFetchCaptionLanguages(): Promise<CaptionLanguage[]> {
  const r = await fetch(`${API}/api/admin/captions/languages`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin caption languages request failed (${r.status})`));
  return data as CaptionLanguage[];
}

export async function adminAddCaptionLanguage(body: Record<string, unknown>): Promise<CaptionLanguage> {
  const r = await fetch(`${API}/api/admin/captions/languages`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Add language failed (${r.status})`));
  return data as CaptionLanguage;
}

export async function adminUpdateCaptionLanguage(code: string, patch: Record<string, unknown>): Promise<CaptionLanguage> {
  const r = await fetch(`${API}/api/admin/captions/languages/${encodeURIComponent(code)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update language failed (${r.status})`));
  return data as CaptionLanguage;
}

export async function adminDeleteCaptionLanguage(code: string): Promise<string> {
  const r = await fetch(`${API}/api/admin/captions/languages/${encodeURIComponent(code)}`, {
    method: 'DELETE', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Delete language failed (${r.status})`));
  return String((data as { detail?: string }).detail ?? 'Deleted.');
}

export async function saveClipCaption(clipId: string, language: string, text: string): Promise<CaptionTrack> {
  return (await authenticatedFetch(`/api/clips/${encodeURIComponent(clipId)}/captions`, {
    method: 'POST',
    body: JSON.stringify({ language, text }),
  })) as CaptionTrack;
}

// --- Video ratios: 9:16 default (Shorts / Reels), user picks, plan-gated --
export type VideoRatio = {
  id: string; aspect: string; label: string; width: number; height: number;
  is_default: boolean; enabled: boolean; min_plan: string;
  plans_allowed: string[]; min_plan_name: string;
};

export async function fetchRatios(): Promise<VideoRatio[]> {
  const r = await fetch(`${API}/api/ratios`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Ratios request failed (${r.status})`));
  return data as VideoRatio[];
}

export async function adminFetchRatios(): Promise<VideoRatio[]> {
  const r = await fetch(`${API}/api/admin/ratios`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin ratios request failed (${r.status})`));
  return data as VideoRatio[];
}

export async function adminUpdateRatio(ratioId: string, patch: Record<string, unknown>): Promise<VideoRatio> {
  const r = await fetch(`${API}/api/admin/ratios/${encodeURIComponent(ratioId)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update ratio failed (${r.status})`));
  return data as VideoRatio;
}

export type ClipRatio = { clip_id: string; ratio: string; label: string; width: number; height: number; is_default?: boolean };

export async function setClipRatio(clipId: string, ratio: string, planSlug: string): Promise<ClipRatio> {
  return (await authenticatedFetch(`/api/clips/${encodeURIComponent(clipId)}/ratio`, {
    method: 'POST',
    body: JSON.stringify({ ratio, plan_slug: planSlug }),
  })) as ClipRatio;
}

export async function fetchClipRatio(clipId: string): Promise<ClipRatio> {
  return (await authenticatedFetch(`/api/clips/${encodeURIComponent(clipId)}/ratio`)) as ClipRatio;
}

// --- Country lock: set once at signup, user can never change it ------------
export type UserCountry = {
  email: string; country: string | null; currency: string | null;
  locked: boolean; set_at: number | null; source: string | null;
};

export const COUNTRY_OPTIONS: { code: string; name: string }[] = [
  { code: 'IN', name: 'India' }, { code: 'US', name: 'United States' },
  { code: 'GB', name: 'United Kingdom' }, { code: 'CA', name: 'Canada' },
  { code: 'AU', name: 'Australia' }, { code: 'NZ', name: 'New Zealand' },
  { code: 'AE', name: 'UAE' }, { code: 'SA', name: 'Saudi Arabia' },
  { code: 'SG', name: 'Singapore' }, { code: 'MY', name: 'Malaysia' },
  { code: 'DE', name: 'Germany' }, { code: 'FR', name: 'France' },
  { code: 'NL', name: 'Netherlands' }, { code: 'ES', name: 'Spain' },
  { code: 'IT', name: 'Italy' }, { code: 'BR', name: 'Brazil' },
  { code: 'ZA', name: 'South Africa' }, { code: 'NG', name: 'Nigeria' },
  { code: 'KE', name: 'Kenya' }, { code: 'JP', name: 'Japan' },
  { code: 'KR', name: 'South Korea' }, { code: 'BD', name: 'Bangladesh' },
  { code: 'PK', name: 'Pakistan' }, { code: 'LK', name: 'Sri Lanka' },
  { code: 'NP', name: 'Nepal' },
];

export function currencyForCountry(country: string | null): string {
  return country === 'IN' ? 'INR' : 'USD';
}

export async function fetchGeoCountry(): Promise<{ country: string | null; source: string; default_suggestion?: string }> {
  const r = await fetch(`${API}/api/geo/country`, { cache: 'no-store' });
  return r.json() as Promise<{ country: string | null; source: string; default_suggestion?: string }>;
}

export async function fetchUserCountry(): Promise<UserCountry> {
  return (await authenticatedFetch('/api/user/country')) as UserCountry;
}

/** The visitor's explicit region choice ("Change region" link on the
 *  pricing pages). Stored locally, never sent to the server as a
 *  billing currency — checkout always resolves currency from the
 *  country locked at signup. */
const REGION_CHOICE_KEY = 'shortsage-region';

export function getRegionChoice(): string | null {
  try {
    const v = window.localStorage.getItem(REGION_CHOICE_KEY);
    return v && /^[A-Z]{2}$/.test(v) ? v : null;
  } catch {
    return null;
  }
}

export function setRegionChoice(country: string): void {
  try {
    window.localStorage.setItem(REGION_CHOICE_KEY, country.toUpperCase());
  } catch {
    /* storage unavailable — the choice just does not persist */
  }
}

export function clearRegionChoice(): void {
  try {
    window.localStorage.removeItem(REGION_CHOICE_KEY);
  } catch {
    /* ignore */
  }
}

export type CurrencyResolution = { currency: 'INR' | 'USD'; country: string; source: string };

/** The ONE currency resolver every price page uses. Precedence:
 *  (1) the country locked at signup for a signed-in user,
 *  (2) the visitor's explicit "Change region" choice,
 *  (3) server IP geolocation (/api/geo/country),
 *  (4) the browser timezone (Asia/Kolkata -> IN),
 *  (5) INR default. The server's /api/plans nulls the other
 *  currency for the returned country, so the page can only ever
 *  render this currency's prices. */
export async function resolveCurrency(): Promise<CurrencyResolution> {
  try {
    const uc = await fetchUserCountry();
    if (uc.country) {
      return { currency: currencyForCountry(uc.country) as 'INR' | 'USD', country: uc.country, source: 'locked-country' };
    }
  } catch {
    /* not signed in — fall through to the visitor paths */
  }
  const choice = getRegionChoice();
  if (choice) {
    return { currency: currencyForCountry(choice) as 'INR' | 'USD', country: choice, source: 'region-choice' };
  }
  try {
    const geo = await fetchGeoCountry();
    if (geo.country) {
      return { currency: currencyForCountry(geo.country) as 'INR' | 'USD', country: geo.country, source: geo.source };
    }
  } catch {
    /* fall through to the timezone hint */
  }
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
    if (tz === 'Asia/Kolkata' || tz === 'Asia/Calcutta') {
      return { currency: 'INR', country: 'IN', source: 'browser-timezone' };
    }
  } catch {
    /* fall through to the INR default */
  }
  return { currency: 'INR', country: 'IN', source: 'default-inr' };
}

export async function setUserCountry(country: string): Promise<UserCountry> {
  return (await authenticatedFetch('/api/user/country', {
    method: 'POST',
    body: JSON.stringify({ country }),
  })) as UserCountry;
}

// --- Watermark: burned into the video pixels, text + logo separately ---
export type WatermarkSettings = {
  text_enabled: boolean; logo_enabled: boolean; text: string;
  logo_url: string; logo_key: string;
  text_position: string; logo_position: string;
  opacity: number; font_size: number; text_color: string;
  move_enabled: boolean; move_interval_sec: number;
  tile_enabled: boolean; tile_opacity: number;
};

export type WatermarkPublicSettings = WatermarkSettings & { watermark_on: boolean };

export const WATERMARK_POSITIONS = [
  { value: 'top-left', label: 'Top left' },
  { value: 'top-right', label: 'Top right' },
  { value: 'bottom-left', label: 'Bottom left' },
  { value: 'bottom-right', label: 'Bottom right' },
];

/** Watermark is forced ON for Free + Creator, OFF for Studio Pro + Business. */
export function watermarkLabel(watermark: boolean): string {
  return watermark ? 'ShortSage watermark on' : 'No watermark';
}

export async function fetchWatermarkSettings(planSlug?: string): Promise<WatermarkPublicSettings> {
  const q = planSlug ? `?plan_slug=${encodeURIComponent(planSlug)}` : '';
  const r = await fetch(`${API}/api/watermark/settings${q}`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Watermark settings request failed (${r.status})`));
  return data as WatermarkPublicSettings;
}

export async function adminFetchWatermark(): Promise<WatermarkSettings> {
  const r = await fetch(`${API}/api/admin/watermark`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin watermark request failed (${r.status})`));
  return data as WatermarkSettings;
}

export async function adminUpdateWatermark(patch: Record<string, unknown>): Promise<WatermarkSettings> {
  const r = await fetch(`${API}/api/admin/watermark`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Watermark update failed (${r.status})`));
  return data as WatermarkSettings;
}

// --- Your watermark: a paid user uploads THEIR OWN logo, and it
// REPLACES the ShortSage mark on their clips (one mark only).
// Free users keep the ShortSage watermark forced ON.
export type UserWatermarkStatus = {
  email: string; plan_slug: string; plan_name: string;
  can_upload: boolean; has_logo: boolean;
  // Single on/off field: `active` is the honest render-time answer
  // (paid plan + logo + enabled). The server also returns the raw
  // `enabled` toggle, but the UI never reads it — one field only.
  active: boolean; updated_at: number | null;
};

export async function fetchMyWatermark(): Promise<UserWatermarkStatus> {
  return (await authenticatedFetch('/api/me/watermark')) as UserWatermarkStatus;
}

export async function setMyWatermarkEnabled(enabled: boolean): Promise<UserWatermarkStatus> {
  return (await authenticatedFetch('/api/me/watermark', {
    method: 'PATCH', body: JSON.stringify({ enabled }),
  })) as UserWatermarkStatus;
}

export async function deleteMyWatermark(): Promise<UserWatermarkStatus> {
  return (await authenticatedFetch('/api/me/watermark/logo', { method: 'DELETE' })) as UserWatermarkStatus;
}

/** Multipart upload — authenticatedFetch always sends JSON, so the
 *  file upload has its own call (same auth + one refresh retry). */
export async function uploadMyWatermark(file: File): Promise<UserWatermarkStatus> {
  const { authHeaders, refreshSession, clearSession } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const form = new FormData();
  form.append('file', file);
  const headers: Record<string, string> = { ...deviceHeaders(), ...authHeaders() };
  let r = await fetch(`${API}/api/me/watermark/logo`, { method: 'POST', headers, body: form, cache: 'no-store' });
  if (r.status === 401) {
    const refreshed = await refreshSession();
    if (refreshed) {
      r = await fetch(`${API}/api/me/watermark/logo`, { method: 'POST', headers: { ...headers, ...authHeaders() }, body: form, cache: 'no-store' });
    }
  }
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) { clearSession(); throw new ApiError(401, errorDetail(data, 'Your session expired. Sign in again.')); }
  if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Upload failed (${r.status})`));
  return data as UserWatermarkStatus;
}

/** The stored logo as a browser object URL (for the settings-page
 *  preview). The caller must revoke the URL when done. */
export async function fetchMyWatermarkLogoUrl(): Promise<string> {
  const { authHeaders, refreshSession } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  let r = await fetch(`${API}/api/me/watermark/logo`, {
    headers: { ...deviceHeaders(), ...authHeaders() }, cache: 'no-store',
  });
  if (r.status === 401 && (await refreshSession())) {
    r = await fetch(`${API}/api/me/watermark/logo`, {
      headers: { ...deviceHeaders(), ...authHeaders() }, cache: 'no-store',
    });
  }
  if (!r.ok) throw new ApiError(r.status, 'Could not load your watermark logo.');
  return URL.createObjectURL(await r.blob());
}

export async function adminSetUserCountry(userId: string, country: string): Promise<UserCountry & { audit: unknown[] }> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/country`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ country }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin country change failed (${r.status})`));
  return data as UserCountry & { audit: unknown[] };
}

// --- Rate limits: admin-configurable (whole API, 429 + Retry-After) -------
export type RateLimitRule = {
  limit: number; window_seconds: number; lock_seconds: number;
  enabled: boolean; description: string; per_plan: Record<string, number> | null;
};

export type RateLimitsConfig = {
  version: number; note: string; rules: Record<string, RateLimitRule>;
};

export async function adminFetchRateLimits(): Promise<RateLimitsConfig> {
  const r = await fetch(`${API}/api/admin/rate-limits`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Rate limits request failed (${r.status})`));
  return data as RateLimitsConfig;
}

export async function adminUpdateRateLimits(patch: { rules: Record<string, Record<string, unknown>> }): Promise<RateLimitsConfig> {
  const r = await fetch(`${API}/api/admin/rate-limits`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Rate limits update failed (${r.status})`));
  return data as RateLimitsConfig;
}

export async function adminResetRateLimits(): Promise<string> {
  const r = await fetch(`${API}/api/admin/rate-limits/reset`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Rate limits reset failed (${r.status})`));
  return String((data as { detail?: string }).detail ?? 'Counters cleared.');
}

// --- Live progress: real stages, honest percent, SSE + polling ----------
export type JobStage = { key: string; label: string; state: 'done' | 'active' | 'waiting' };

export type JobProgress = {
  id: string; project_id: string | null; video_name: string; user_email: string | null;
  demo: boolean; status: string; stage: string; stage_label: string;
  percent: number; message: string;
  current_clip: number | null; total_clips: number | null;
  error: string | null;
  elapsed_seconds: number; eta_seconds: number; eta_is_estimate: boolean;
  stages: JobStage[]; updated_at: number;
};

export const API_BASE = API;

export async function createDemoJob(videoName: string, projectId?: string, durationSec?: number, sizeMb?: number): Promise<JobProgress> {
  return (await authenticatedFetch('/api/jobs', {
    method: 'POST',
    body: JSON.stringify({ video_name: videoName, project_id: projectId ?? null, duration_sec: durationSec ?? null, size_mb: sizeMb ?? null }),
  })) as JobProgress;
}

export async function fetchJobProgress(jobId: string): Promise<JobProgress> {
  return (await authenticatedFetch(`/api/jobs/${encodeURIComponent(jobId)}/progress`)) as JobProgress;
}

export async function advanceJob(jobId: string): Promise<JobProgress> {
  return (await authenticatedFetch(`/api/jobs/${encodeURIComponent(jobId)}/advance`, { method: 'POST' })) as JobProgress;
}

export async function cancelJob(jobId: string): Promise<JobProgress> {
  return (await authenticatedFetch(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' })) as JobProgress;
}

export async function fetchJobs(status?: string, limit = 50): Promise<JobProgress[]> {
  const q = new URLSearchParams({ limit: String(limit) });
  if (status) q.set('status', status);
  return (await authenticatedFetch(`/api/jobs?${q.toString()}`)) as JobProgress[];
}

export type UploadResult = {
  project: Project; job: JobProgress; queue_position: number; storage_backend: string;
};

/** Upload a video (mp4/mov/webm) to POST /api/upload. Uses XHR so the
 *  upload bar shows REAL bytes sent (loaded/total from the browser),
 *  not a timer. The API answers 202 when the file is stored and the
 *  validation job is queued — the returned job is then watched with
 *  LiveProgress, which only moves when the worker really validates
 *  the video. A 429 means the 5-uploads-per-hour limit was hit. */
export async function uploadVideo(
  file: File,
  opts: { name?: string; planSlug?: string } = {},
  onProgress?: (loaded: number, total: number) => void,
): Promise<UploadResult> {
  const { authHeaders } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const form = new FormData();
  form.append('file', file);
  if (opts.name) form.append('name', opts.name);
  form.append('plan_slug', opts.planSlug ?? 'starter');
  return new Promise<UploadResult>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${API}/api/upload`);
    for (const [k, v] of Object.entries({ ...authHeaders(), ...deviceHeaders() })) xhr.setRequestHeader(k, v);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded, e.total);
    };
    xhr.onload = () => {
      let data: { detail?: string | Record<string, unknown> } = {};
      try { data = JSON.parse(xhr.responseText) as { detail?: string | Record<string, unknown> }; } catch { /* keep {} */ }
      if (xhr.status === 429) {
        reject(new ApiError(429, String((data.detail as { message?: string } | undefined)?.message ?? data.detail ?? 'Too many uploads — try again later.'), data.detail));
        return;
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        const msg = typeof data.detail === 'object' && data.detail !== null
          ? String((data.detail as { message?: unknown }).message ?? `Upload failed (${xhr.status})`)
          : String(data.detail ?? `Upload failed (${xhr.status})`);
        reject(new ApiError(xhr.status, msg, data.detail));
        return;
      }
      resolve(data as unknown as UploadResult);
    };
    xhr.onerror = () => reject(new Error('Upload failed — could not reach the server. Check your connection and try again.'));
    xhr.send(form);
  });
}

/** mm:ss for elapsed / ETA display. */
export function formatDuration(totalSeconds: number): string {
  const s = Math.max(0, Math.round(totalSeconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

// --- Maintenance mode ---------------------------------------------------------
export type MaintenanceStatus = {
  enabled: boolean;
  message: string;
  retry_after_seconds: number;
  started_at: number | null;
  auto_disable_at: number | null;
  reason: string | null;
};

export type MaintenanceSettings = MaintenanceStatus & {
  allowed_ips: string[];
  allow_admin_bypass: boolean;
};

/** Public status — never blocked by maintenance itself. Returns null
 *  when the API cannot be reached (the site must fail OPEN, never
 *  show a maintenance page because the backend had a hiccup). */
export async function fetchMaintenanceStatus(): Promise<MaintenanceStatus | null> {
  try {
    const r = await fetch(`${API}/api/maintenance/status`, { cache: 'no-store' });
    if (!r.ok) return null;
    return (await r.json()) as MaintenanceStatus;
  } catch {
    return null;
  }
}

export async function adminFetchMaintenance(): Promise<MaintenanceSettings> {
  const r = await fetch(`${API}/api/admin/maintenance`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Maintenance request failed (${r.status})`));
  return data as MaintenanceSettings;
}

export async function adminUpdateMaintenance(patch: Record<string, unknown>): Promise<MaintenanceSettings> {
  const r = await fetch(`${API}/api/admin/maintenance`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Maintenance update failed (${r.status})`));
  return data as MaintenanceSettings;
}

export async function adminBeginUpdate(): Promise<MaintenanceSettings> {
  const r = await fetch(`${API}/api/admin/maintenance/begin-update`, { method: 'POST', credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Begin update failed (${r.status})`));
  return data as MaintenanceSettings;
}

export async function adminEndUpdate(): Promise<MaintenanceSettings> {
  const r = await fetch(`${API}/api/admin/maintenance/end-update`, { method: 'POST', credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `End update failed (${r.status})`));
  return data as MaintenanceSettings;
}

// --- Phase 6: credits, subscriptions, payments, flags, versions --------
// SERVER-ONLY: every balance, price and plan comes from the server.
// The frontend only displays what these calls return — it never
// computes a price, a balance or a plan cap itself.

export type CreditBalance = {
  email: string;
  plan_slug: string;
  plan_name: string;
  period: string;
  minutes_total: number;
  minutes_used: number;
  minutes_remaining: number;
  minutes_held: number;
  clips_total: number;
  clips_used: number;
  clips_remaining: number;
  clips_held: number;
  bonus_minutes: number;
  bonus_clips: number;
  granted_minutes: number;
  granted_clips: number;
};

export type SubscriptionInfo = {
  email: string;
  plan_slug: string;
  plan_name: string;
  billing: string;
  period_start: string;
  period_end: string;
  is_active: boolean;
  gateway: string | null;
};

export type PaymentGatewayInfo = {
  gateway: string;
  name: string;
  currencies: string[];
  configured: boolean;
  /** Admin on/off switch (backend/app/payments.py gateway_settings).
   *  Missing entries default to enabled server-side, so treat
   *  undefined as enabled on the client too. */
  enabled: boolean;
};

export type PaymentOrderResult = {
  order: {
    order_id: string;
    gateway: string;
    gateway_order_id: string | null;
    plan_slug: string;
    billing: string;
    amount_minor: number;
    amount_major: number;
    currency: string;
    status: string;
    created_at: string;
    /** The launch offer when the server applied one (first yearly
     *  purchase only): one month free off the yearly total. Null /
     *  absent when no offer applied — the amount is then the plain
     *  server price. */
    offer?: {
      id: string;
      name: string;
      kind: string;
      months_free: number | null;
      /** Percent off for a percent-off offer (kind
       *  "first_yearly_percent_off"); null for a months-free offer. */
      percent: number | null;
      base_amount_minor: number;
      base_amount_major: number;
      discount_minor: number;
      discount_major: number;
    } | null;
  };
  checkout: Record<string, string | number>;
  // The gateway the server actually used. When the picked gateway
  // failed, the server falls back to the next configured gateway in
  // the admin's priority order and says so here — the user is never
  // silently moved to another gateway.
  gateway_used: string;
  requested_gateway: string;
  fallback_used: boolean;
  attempts: { gateway: string; ok: boolean; detail: string }[];
};

export type FeatureFlags = Record<string, boolean>;

export type VersionEntry = {
  id: string;
  kind: 'build' | 'snapshot';
  version?: string;
  phase?: number;
  created_at: string;
  note?: string;
  covers?: string[];
};

export type RollbackResult = {
  detail: string;
  snapshot_id: string;
  restored: string[];
  not_touched: string[];
};

export async function fetchCredits(): Promise<CreditBalance> {
  return (await authenticatedFetch('/api/billing/credits')) as CreditBalance;
}

export async function fetchSubscription(): Promise<SubscriptionInfo> {
  return (await authenticatedFetch('/api/billing/subscription')) as SubscriptionInfo;
}

/** Razorpay Subscriptions billing (TEST mode only). The gateway is
 *  the source of truth for recurring charges: /subscribe creates a
 *  real Razorpay Subscription and the plan is granted only by a
 *  signature-verified webhook. /verify only confirms the checkout
 *  ("Payment received, activating") — it never grants a plan. */

export type BillingSubscription = {
  user_id: string;
  plan_id: string;
  razorpay_subscription_id: string;
  status: string;
  billing_period: string;
  current_start: number | null;
  current_end: number | null;
  cancel_at_cycle_end: boolean;
  pending_plan_id: string | null;
  pending_billing_period: string | null;
  failures: number;
  created_at: number;
  updated_at: number;
};

export type BillingPayment = {
  user_id: string;
  subscription_id: string | null;
  razorpay_payment_id: string | null;
  razorpay_order_id: string | null;
  amount_paise: number;
  currency: string;
  status: string;
  method: string | null;
  failure_reason: string | null;
  created_at: number;
};

export type BillingMe = {
  email: string;
  plan_slug: string;
  plan_name: string;
  billing: string;
  period_start: string | null;
  period_end: string | null;
  subscription: BillingSubscription | null;
  /** Next billing date (epoch seconds) — null when there is no
   *  subscription. */
  next_billing_date: number | null;
  warnings: string[];
  payments: BillingPayment[];
  razorpay_configured: boolean;
};

export async function fetchBillingMe(): Promise<BillingMe> {
  return (await authenticatedFetch('/api/billing/me')) as BillingMe;
}

export type SubscribeResult = {
  razorpay_subscription_id: string;
  key_id: string | null;
  plan_slug: string;
  period: string;
  status: string;
  resumed?: boolean;
};

export async function subscribeBilling(planId: string, period: string): Promise<SubscribeResult> {
  return (await authenticatedFetch('/api/billing/subscribe', {
    method: 'POST',
    body: JSON.stringify({ plan_id: planId, period }),
  })) as SubscribeResult;
}

export async function verifyBillingCheckout(paymentId: string, subscriptionId: string, signature: string): Promise<{ ok: boolean; detail: string }> {
  return (await authenticatedFetch('/api/billing/verify', {
    method: 'POST',
    body: JSON.stringify({
      razorpay_payment_id: paymentId,
      razorpay_subscription_id: subscriptionId,
      razorpay_signature: signature,
    }),
  })) as { ok: boolean; detail: string };
}

export async function cancelBilling(): Promise<{ razorpay_subscription_id: string; status: string; cancel_at_cycle_end: boolean; current_end: number | null }> {
  return (await authenticatedFetch('/api/billing/cancel', {
    method: 'POST',
  })) as { razorpay_subscription_id: string; status: string; cancel_at_cycle_end: boolean; current_end: number | null };
}

export async function changeBillingPlan(planId: string, period: string): Promise<{ razorpay_subscription_id: string; plan_id: string; billing_period: string; pending_plan_id: string | null; pending_billing_period: string | null; applies: string }> {
  return (await authenticatedFetch('/api/billing/change-plan', {
    method: 'POST',
    body: JSON.stringify({ plan_id: planId, period }),
  })) as { razorpay_subscription_id: string; plan_id: string; billing_period: string; pending_plan_id: string | null; pending_billing_period: string | null; applies: string };
}

export type RazorpayConstructor = new (options: Record<string, unknown>) => { open: () => void };

/** Load the Razorpay Checkout script once (the subscribe flow on
 *  the Upgrade page and the top-up button on the profile both use
 *  it). Returns the window.Razorpay constructor, or null when the
 *  script could not be loaded. */
let razorpayScriptPromise: Promise<RazorpayConstructor | null> | null = null;
export function loadRazorpayCheckout(): Promise<RazorpayConstructor | null> {
  if (typeof window === 'undefined') return Promise.resolve(null);
  const w = window as unknown as { Razorpay?: RazorpayConstructor };
  if (w.Razorpay) return Promise.resolve(w.Razorpay);
  if (!razorpayScriptPromise) {
    razorpayScriptPromise = new Promise((resolve) => {
      const script = document.createElement('script');
      script.src = 'https://checkout.razorpay.com/v1/checkout.js';
      script.async = true;
      script.onload = () => resolve((window as unknown as { Razorpay?: RazorpayConstructor }).Razorpay ?? null);
      script.onerror = () => resolve(null);
      document.body.appendChild(script);
    });
  }
  return razorpayScriptPromise;
}

export type TopupOrder = {
  razorpay_order_id: string;
  key_id: string | null;
  amount_minor: number;
  currency: string;
  pack_id: string;
  minutes: number;
  valid_days: number;
};

export async function createTopup(packId = 'topup-60'): Promise<TopupOrder> {
  return (await authenticatedFetch('/api/billing/topup', {
    method: 'POST',
    body: JSON.stringify({ pack_id: packId }),
  })) as TopupOrder;
}

export async function verifyTopup(paymentId: string, orderId: string, signature: string): Promise<{ razorpay_order_id: string; status: string; detail: string }> {
  return (await authenticatedFetch('/api/billing/topup/verify', {
    method: 'POST',
    body: JSON.stringify({
      razorpay_payment_id: paymentId,
      razorpay_order_id: orderId,
      razorpay_signature: signature,
    }),
  })) as { razorpay_order_id: string; status: string; detail: string };
}

export type StorageUsage = {
  email: string;
  plan_slug: string;
  plan_name: string;
  usage_bytes: number;
  limit_bytes: number;
  usage_gb: number;
  limit_gb: number;
  percent_used: number;
  over_quota: boolean;
  projects: { project_id: string; name: string | null; expires_at: string | null; total_bytes: number }[];
};

/** Storage meter — real on-disk usage vs the plan limit, server-side
 *  (GET /api/me/storage). Deleting a project drops the number
 *  immediately because the server sums real files on every call. */
export async function fetchStorage(): Promise<StorageUsage> {
  return (await authenticatedFetch('/api/me/storage')) as StorageUsage;
}

export async function fetchFlags(): Promise<FeatureFlags> {
  const r = await fetch(`${API}/api/flags`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Flags request failed: ${r.status}`);
  return ((await r.json()) as { flags: FeatureFlags }).flags;
}

export async function fetchPaymentGateways(): Promise<PaymentGatewayInfo[]> {
  const r = await fetch(`${API}/api/payments/gateways`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Gateways request failed: ${r.status}`);
  return r.json() as Promise<PaymentGatewayInfo[]>;
}

export async function createPaymentOrder(
  gateway: string, planSlug: string, billing: string,
  idempotencyKey?: string, phone?: string,
): Promise<PaymentOrderResult> {
  // SERVER-ONLY: only gateway + plan + billing are sent — never an
  // amount, price, currency or discount; the server computes all
  // pricing. The caller generates one fresh Idempotency-Key per
  // checkout attempt and reuses it only when retrying that same
  // attempt, so a double-submit returns the same pending order.
  // The optional phone number is only used where a gateway requires
  // it (Easybuzz) and is never used for pricing.
  const key = (idempotencyKey || '').trim() || crypto.randomUUID();
  const body: Record<string, string> = { gateway, plan_slug: planSlug, billing };
  if ((phone || '').trim()) body.phone = (phone || '').trim();
  return (await authenticatedFetch('/api/payments/order', {
    method: 'POST',
    headers: { 'Idempotency-Key': key },
    body: JSON.stringify(body),
  })) as PaymentOrderResult;
}

export async function fetchPaymentOrder(orderId: string): Promise<PaymentOrderResult['order']> {
  return (await authenticatedFetch(`/api/payments/order/${encodeURIComponent(orderId)}`)) as PaymentOrderResult['order'];
}

export async function finalizePaymentOrder(
  orderId: string,
): Promise<{ ok: boolean; order: PaymentOrderResult['order']; activated: boolean }> {
  // Called when the buyer returns from PayPal / PhonePe. The server
  // captures the payment (PayPal) or checks its status (PhonePe)
  // and activates the plan exactly once — the same as a webhook.
  return (await authenticatedFetch(`/api/payments/order/${encodeURIComponent(orderId)}/finalize`, {
    method: 'POST',
  })) as { ok: boolean; order: PaymentOrderResult['order']; activated: boolean };
}

function adminError(data: unknown, fallback: string): Error {
  return new Error(String((data as { detail?: string }).detail ?? fallback));
}

export async function adminListCredits(): Promise<CreditBalance[]> {
  const r = await fetch(`${API}/api/admin/credits`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Credits request failed (${r.status})`);
  return (data as { balances: CreditBalance[] }).balances ?? [];
}

/** Admin users dashboard — one row per real Supabase user, joined
 *  server-side with plan / status / storage / credits. All counts
 *  come from the API; nothing here is hardcoded or sample data. */
export type AdminUser = {
  email: string;
  plan: string;
  plan_name: string;
  status: 'active' | 'blocked' | 'banned';
  storage_used_bytes: number;
  storage_used: string;
  credits_balance: { minutes_remaining: number; clips_remaining: number; minutes_total: number; clips_total: number };
  joined_at: string | null;
};

export type AdminUsersStats = {
  total: number;
  vip: number;
  free: number;
  banned: number;
  blocked: number;
  active: number;
};

export type AdminUsersResponse = {
  users: AdminUser[];
  total: number;
  limit: number;
  offset: number;
  stats: AdminUsersStats;
};

export async function adminListUsers(
  opts: { limit?: number; offset?: number; search?: string } = {},
): Promise<AdminUsersResponse> {
  const params = new URLSearchParams();
  if (opts.limit !== undefined) params.set('limit', String(opts.limit));
  if (opts.offset !== undefined) params.set('offset', String(opts.offset));
  if (opts.search) params.set('search', opts.search);
  const q = params.toString();
  const r = await fetch(`${API}/api/admin/users${q ? `?${q}` : ''}`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Users request failed (${r.status})`);
  return data as AdminUsersResponse;
}

/** Ban a user (Part 6). The reason is required server-side — the
 *  call fails with 422 without one, so the admin page always asks
 *  for it first. */
export async function adminBanUser(email: string, reason: string): Promise<{ email: string; banned: boolean; reason: string }> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(email)}/ban`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ reason }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Ban failed (${r.status})`);
  return data as { email: string; banned: boolean; reason: string };
}

/** Lift a user's ban (Part 6). Unbanning restores the account fully
 *  — login and API calls work again immediately. */
export async function adminUnbanUser(email: string): Promise<{ email: string; banned: boolean; detail: string }> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(email)}/unban`, {
    method: 'POST',
    credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Unban failed (${r.status})`);
  return data as { email: string; banned: boolean; detail: string };
}

export async function adminGetCredits(
  email: string,
): Promise<{ balance: CreditBalance; ledger: { ts: number; kind: string; minutes: number; clips: number; reason: string }[] }> {
  const r = await fetch(`${API}/api/admin/credits/${encodeURIComponent(email)}`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Credits request failed (${r.status})`);
  return data as { balance: CreditBalance; ledger: { ts: number; kind: string; minutes: number; clips: number; reason: string }[] };
}

export async function adminGrantCredits(
  body: { email: string; minutes: number; clips: number; reason?: string },
): Promise<CreditBalance> {
  const r = await fetch(`${API}/api/admin/credits/grant`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Grant failed (${r.status})`);
  return data as CreditBalance;
}

export async function adminAdjustCredits(
  body: { email: string; minutes_delta: number; clips_delta: number; reason?: string },
): Promise<CreditBalance> {
  const r = await fetch(`${API}/api/admin/credits/adjust`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Adjust failed (${r.status})`);
  return data as CreditBalance;
}

export type AdminSubscription = {
  email: string;
  plan_slug: string;
  billing: string;
  period_start: string;
  period_end: string;
  status: string;
};

export async function adminListSubscriptions(): Promise<AdminSubscription[]> {
  const r = await fetch(`${API}/api/admin/subscriptions`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Subscriptions request failed (${r.status})`);
  return (data as { subscriptions: AdminSubscription[] }).subscriptions ?? [];
}

export async function adminSetUserPlan(
  email: string, body: { plan_slug: string; billing?: string },
): Promise<AdminSubscription> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(email)}/plan`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Set plan failed (${r.status})`);
  return data as AdminSubscription;
}

export async function adminCancelUserPlan(email: string): Promise<AdminSubscription> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(email)}/cancel`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Cancel failed (${r.status})`);
  return data as AdminSubscription;
}

export type GatewayBalanceStatus = 'ok' | 'not_supported' | 'not_configured' | 'error';

export type GatewayBalance = {
  gateway: string;
  name: string;
  status: GatewayBalanceStatus;
  /** Real balance exactly as the gateway returned it; null for
   *  every non-ok status — a gateway with no balance API or a
   *  failed call never shows a number, not even 0. */
  balance: number | null;
  currency: string | null;
  note: string | null;
};

export async function adminFetchGatewayBalances(): Promise<GatewayBalance[]> {
  const r = await fetch(`${API}/api/admin/payments/balances`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Balances request failed (${r.status})`);
  return (data as { balances: GatewayBalance[] }).balances ?? [];
}

export async function adminListGateways(): Promise<PaymentGatewayInfo[]> {
  const r = await fetch(`${API}/api/admin/payments/gateways`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Gateways request failed (${r.status})`);
  return data as PaymentGatewayInfo[];
}

export async function adminSetGatewayKeys(
  gateway: string, body: Record<string, string> | { enabled: boolean },
): Promise<{ ok: boolean; gateway: string; configured: boolean; enabled?: boolean }> {
  const r = await fetch(`${API}/api/admin/payments/gateways/${gateway}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Save keys failed (${r.status})`);
  return data as { ok: boolean; gateway: string; configured: boolean; enabled?: boolean };
}

export async function adminGetGatewayPriority(
): Promise<{ order: string[]; default: string[] }> {
  const r = await fetch(`${API}/api/admin/payments/priority`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Priority request failed (${r.status})`);
  return data as { order: string[]; default: string[] };
}

export async function adminSetGatewayPriority(
  order: string[],
): Promise<{ ok: boolean; order: string[] }> {
  const r = await fetch(`${API}/api/admin/payments/priority`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ order }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Save priority failed (${r.status})`);
  return data as { ok: boolean; order: string[] };
}

export async function adminListOrders(): Promise<PaymentOrderResult['order'][]> {
  const r = await fetch(`${API}/api/admin/payments/orders`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Orders request failed (${r.status})`);
  return (data as { orders: PaymentOrderResult['order'][] }).orders ?? [];
}

export type PaymentAuditEvent = {
  ts: number;
  at: string;
  event: string;
  order_id: string | null;
  email: string | null;
  detail: string;
};

export async function adminListAudit(limit = 100): Promise<PaymentAuditEvent[]> {
  const r = await fetch(`${API}/api/admin/payments/audit?limit=${limit}`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Audit request failed (${r.status})`);
  return (data as { events: PaymentAuditEvent[] }).events ?? [];
}

export type AdminAuditEvent = {
  ts: number;
  at: string;
  event: string;
  source: 'admin' | 'payments' | 'credits' | 'country' | 'devices' | 'security' | string;
  email: string | null;
  detail: string;
  order_id?: string | null;
  device_id?: string | null;
  ip?: string;
};

/** Combined audit log (admin actions + payments + credits + country +
 *  devices + security events), newest first. Read-only — no endpoint
 *  edits or deletes audit entries. */
export async function fetchAdminAudit(limit = 200, source?: string): Promise<AdminAuditEvent[]> {
  const q = new URLSearchParams({ limit: String(limit) });
  if (source && source !== 'all') q.set('source', source);
  const r = await fetch(`${API}/api/admin/audit?${q.toString()}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Audit request failed (${r.status})`);
  return (data as { events: AdminAuditEvent[] }).events ?? [];
}

export async function adminRefundOrder(
  orderId: string, reason?: string,
): Promise<{ ok: boolean; order: PaymentOrderResult['order']; refunded: boolean }> {
  const r = await fetch(`${API}/api/admin/payments/orders/${encodeURIComponent(orderId)}/refund`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ reason: reason || '' }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Refund failed (${r.status})`);
  return data as { ok: boolean; order: PaymentOrderResult['order']; refunded: boolean };
}

export async function adminListFlags(): Promise<FeatureFlags> {
  const r = await fetch(`${API}/api/admin/flags`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Flags request failed (${r.status})`);
  return (data as { flags: FeatureFlags }).flags;
}

export async function adminSetFlags(flags: FeatureFlags): Promise<FeatureFlags> {
  const r = await fetch(`${API}/api/admin/flags`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ flags }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Flags update failed (${r.status})`);
  return (data as { flags: FeatureFlags }).flags;
}

export async function adminListVersions(): Promise<VersionEntry[]> {
  const r = await fetch(`${API}/api/admin/versions`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Versions request failed (${r.status})`);
  return (data as { entries: VersionEntry[] }).entries ?? [];
}

export async function adminRollback(snapshotId: string): Promise<RollbackResult> {
  const r = await fetch(`${API}/api/admin/versions/${encodeURIComponent(snapshotId)}/rollback`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Rollback failed (${r.status})`);
  return data as RollbackResult;
}

// --- Notifications (in-app bell) ---
export type NotificationItem = {
  id: string;
  audience: string;
  type: string;
  title: string;
  body: string;
  link: string | null;
  read: boolean;
  created_at: string;
  email_status: 'sent' | 'skipped-no-smtp' | 'failed' | 'not-applicable';
};

export async function fetchNotifications(): Promise<NotificationItem[]> {
  // authenticatedFetch returns the parsed JSON (and throws ApiError
  // on any non-OK status) — there is no Response to inspect.
  const data = (await authenticatedFetch('/api/notifications')) as { notifications: NotificationItem[] };
  return data.notifications ?? [];
}

export async function fetchUnreadCount(): Promise<number> {
  const data = (await authenticatedFetch('/api/notifications/unread-count')) as { unread_count: number };
  return data.unread_count ?? 0;
}

export async function markNotificationRead(id: string): Promise<void> {
  await authenticatedFetch(`/api/notifications/${encodeURIComponent(id)}/read`, { method: 'POST' });
}

export async function markAllNotificationsRead(): Promise<number> {
  const data = (await authenticatedFetch('/api/notifications/read-all', { method: 'POST' })) as { marked_read: number };
  return data.marked_read ?? 0;
}

export async function adminFetchNotifications(): Promise<NotificationItem[]> {
  const r = await fetch(`${API}/api/admin/notifications`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Admin notifications request failed (${r.status})`);
  return (data as { notifications: NotificationItem[] }).notifications ?? [];
}

export async function adminMarkNotificationRead(id: string): Promise<void> {
  const r = await fetch(`${API}/api/admin/notifications/${encodeURIComponent(id)}/read`, {
    method: 'POST', credentials: 'include',
  });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw adminError(data, `Mark read failed (${r.status})`);
  }
}

export async function adminMarkAllNotificationsRead(): Promise<number> {
  const r = await fetch(`${API}/api/admin/notifications/read-all`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Mark all read failed (${r.status})`);
  return (data as { marked_read: number }).marked_read ?? 0;
}

export type BroadcastResult = {
  recipients: number;
  emails_sent: number;
  emails_skipped: number;
  emails_failed: number;
  sent_to: string[];
};

export async function adminBroadcast(
  body: { audience: string; type?: string; title: string; body: string; link?: string | null },
): Promise<BroadcastResult> {
  const r = await fetch(`${API}/api/admin/notifications/broadcast`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Broadcast failed (${r.status})`);
  return data as BroadcastResult;
}

// --- Beta features (early access, percentage rollout) ---
export type BetaFeature = {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  status: 'beta' | 'released';
  free_rollout_percent: number;
  paid_rollout_percent: number;
  created_at: string | null;
  updated_at: string | null;
  can_access?: boolean;
  recipients?: { known_users: number; paid_users: number; free_users: number; recipients: number; paid_recipients: number; free_recipients: number };
};

export async function fetchMyBetaFeatures(): Promise<BetaFeature[]> {
  const data = (await authenticatedFetch('/api/beta-features')) as { features: BetaFeature[] };
  return data.features ?? [];
}

export async function adminListBetaFeatures(): Promise<BetaFeature[]> {
  const r = await fetch(`${API}/api/admin/beta-features`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Beta features request failed (${r.status})`);
  return (data as { features: BetaFeature[] }).features ?? [];
}

export async function adminCreateBetaFeature(
  body: { name: string; description?: string; enabled?: boolean; free_rollout_percent?: number; paid_rollout_percent?: number },
): Promise<BetaFeature> {
  const r = await fetch(`${API}/api/admin/beta-features`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Create beta feature failed (${r.status})`);
  return (data as { feature: BetaFeature }).feature;
}

export async function adminUpdateBetaFeature(
  id: string,
  body: { name?: string; description?: string; enabled?: boolean; free_rollout_percent?: number; paid_rollout_percent?: number },
): Promise<BetaFeature> {
  const r = await fetch(`${API}/api/admin/beta-features/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Update beta feature failed (${r.status})`);
  return (data as { feature: BetaFeature }).feature;
}

export async function adminDeleteBetaFeature(id: string): Promise<void> {
  const r = await fetch(`${API}/api/admin/beta-features/${encodeURIComponent(id)}`, {
    method: 'DELETE', credentials: 'include',
  });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw adminError(data, `Delete beta feature failed (${r.status})`);
  }
}

export async function adminReleaseBetaFeature(id: string): Promise<BetaFeature> {
  const r = await fetch(`${API}/api/admin/beta-features/${encodeURIComponent(id)}/release`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Release beta feature failed (${r.status})`);
  return (data as { feature: BetaFeature }).feature;
}

// --- Live Watch (Phase 8A watch-only + 8B live cutter) -------------------
export type LiveWatchMoment = {
  id: string; stream_time: number; title: string; reason: string;
  status: string; clip_id: string | null; window_start: number; window_end: number;
  chat_rate: number; chat_baseline: number; score: number; created_at: string;
  job_id?: string | null; cut_error?: string | null; extended?: boolean;
  auto_published?: boolean; youtube_video_id?: string | null; youtube_url?: string | null;
  auto_publish_note?: string | null; auto_publish_error?: string | null;
};

export type LiveWatchSession = {
  id: string; user_email: string; project_id: string | null; video_id: string;
  channel_id: string; channel_title: string; status: string; mode: string;
  auto_publish: boolean; latency_offset_sec: number; clip_sec: number;
  started_at: string; ended_at: string | null; quota_used: number;
  minutes_watched: number; moments: LiveWatchMoment[]; auto_published: number;
  acknowledged: boolean; chat_rate_last_10s: number; chat_rate_baseline: number;
  credits_held?: number; note?: string;
  capture_enabled?: boolean; capture_status?: string; capture_note?: string | null;
  auto_cut_count?: number; stt_last_sec?: number | null; stt_avg_sec?: number | null;
  stt_chunks?: number; buffer_segments?: number; transcript_language?: string | null;
  auto_publish_requested?: boolean; auto_publish_forced_off?: boolean;
  auto_publish_note?: string | null;
};

export const LIVE_WATCH_WARNING =
  "You are watching someone else's live stream. ShortSage cuts clips live and never downloads the video. Only post clips you have the right to use — the original creator can report re-uploads.";

export async function fetchLiveWatchSessions(): Promise<{ sessions: LiveWatchSession[]; quota: { total_units: number }; quota_stop_at: number }> {
  return (await authenticatedFetch('/api/live-watch')) as { sessions: LiveWatchSession[]; quota: { total_units: number }; quota_stop_at: number };
}

export async function startLiveWatch(body: {
  video_id?: string; live_url?: string; mode: string; auto_publish: boolean;
  clip_sec: number; latency_offset_sec: number; acknowledged: boolean;
}): Promise<LiveWatchSession> {
  return (await authenticatedFetch('/api/live-watch/start', {
    method: 'POST', body: JSON.stringify(body),
  })) as LiveWatchSession;
}

export async function fetchLiveWatchSession(id: string): Promise<LiveWatchSession> {
  return (await authenticatedFetch(`/api/live-watch/${encodeURIComponent(id)}`)) as LiveWatchSession;
}

export async function stopLiveWatch(id: string): Promise<LiveWatchSession> {
  return (await authenticatedFetch(`/api/live-watch/${encodeURIComponent(id)}/stop`, {
    method: 'POST',
  })) as LiveWatchSession;
}

export async function dismissLiveWatchMoment(sessionId: string, momentId: string): Promise<LiveWatchSession> {
  return (await authenticatedFetch(`/api/live-watch/${encodeURIComponent(sessionId)}/moments/${encodeURIComponent(momentId)}/dismiss`, {
    method: 'POST',
  })) as LiveWatchSession;
}

export async function cutLiveWatchMoment(sessionId: string, momentId: string): Promise<LiveWatchSession & { job_id?: string; detail?: string; clip_id?: string | null }> {
  return (await authenticatedFetch(`/api/live-watch/${encodeURIComponent(sessionId)}/moments/${encodeURIComponent(momentId)}/cut`, {
    method: 'POST',
  })) as LiveWatchSession & { job_id?: string; detail?: string; clip_id?: string | null };
}

export type LiveWatchSettings = {
  poll_floor_sec: number; detect_every_sec: number; spike_multiplier: number;
  spike_min_per_10s: number; baseline_window_sec: number; dedup_window_sec: number;
  max_concurrent: number; max_per_user: number; max_hours_per_session: number;
  max_moments_auto_cut: number; auto_publish_cap: number;
  quota_daily_limit: number; quota_stop_pct: number; hold_minutes: number;
};

export async function adminFetchLiveWatch(): Promise<{
  sessions: LiveWatchSession[]; active_count: number;
  quota: { total_units: number; by_method: Record<string, number> };
  quota_stop_at: number; settings: LiveWatchSettings; feature_id: string | null;
}> {
  const r = await fetch(`${API}/api/admin/live-watch`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Live Watch request failed (${r.status})`);
  return data as {
    sessions: LiveWatchSession[]; active_count: number;
    quota: { total_units: number; by_method: Record<string, number> };
    quota_stop_at: number; settings: LiveWatchSettings; feature_id: string | null;
  };
}

export async function adminStopLiveWatch(id: string): Promise<LiveWatchSession> {
  const r = await fetch(`${API}/api/admin/live-watch/${encodeURIComponent(id)}/stop`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Stop failed (${r.status})`);
  return data as LiveWatchSession;
}

export async function adminFetchLiveWatchSettings(): Promise<LiveWatchSettings> {
  const r = await fetch(`${API}/api/admin/live-watch/settings`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Settings request failed (${r.status})`);
  return data as LiveWatchSettings;
}

export async function adminUpdateLiveWatchSettings(patch: Partial<LiveWatchSettings>): Promise<LiveWatchSettings> {
  const r = await fetch(`${API}/api/admin/live-watch/settings`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Settings update failed (${r.status})`);
  return data as LiveWatchSettings;
}

// --- Weekly usage limits + fair-use safety limits ----------------
// Every number comes from the server. The frontend never hardcodes
// a limit: GET /api/usage returns the user's own used/limit/reset
// times, and plan cards read weekly_minutes from the plan record.
// There is no daily minute limit. Safety limits are admin-only
// and are never shown on any user-facing page.

export type UsageWindow = { used: number; limit: number; resets_at: string | null };

/** One Extra-minutes bucket: top-up, referral bonus, promo or an
 *  admin grant. `source` is the backend's own word; the UI maps it
 *  to a plain label (see lib/topup.ts). Expired / revoked buckets
 *  never appear here — GET /api/usage lists live buckets only. */
export type MinuteBucket = {
  id: string;
  source: 'topup' | 'referral' | 'promo' | 'admin_grant' | 'compensation' | string;
  minutes_total: number;
  minutes_remaining: number;
  expires_at: string | null;
  pack_id: string | null;
  status?: string;
};

export type UsageSummary = {
  timezone: string;
  /** This week's processing minutes. The week is 7 days from the
   *  user's billing/renewal date — never Monday. resets_at is the
   *  user's actual reset date/time. */
  weekly: UsageWindow;
  topup_minutes: number;
  /** Total remaining across all live buckets (top-up + referral +
   *  promo + grants). Kept in sync with `topup_minutes` by the
   *  server; the UI reads `extra_minutes` and `buckets`. */
  extra_minutes: number;
  buckets: MinuteBucket[];
  storage: { used_bytes: number; limit_bytes: number };
};

/** The signed-in user's weekly processing-minute usage.
 *  The week is anchored to the billing/renewal date; resets follow
 *  the user's timezone (GET /api/me/settings). */
export async function fetchUsage(): Promise<UsageSummary> {
  return (await authenticatedFetch('/api/usage')) as UsageSummary;
}

export type MeSettings = { timezone: string };

export async function fetchMeSettings(): Promise<MeSettings> {
  return (await authenticatedFetch('/api/me/settings')) as MeSettings;
}

export async function updateMeSettings(timezone: string): Promise<MeSettings> {
  return (await authenticatedFetch('/api/me/settings', {
    method: 'PUT',
    body: JSON.stringify({ timezone }),
  })) as MeSettings;
}

// --- Admin: usage report + safety events + abuse flags + overrides ---
// All admin calls use the existing cookie session (credentials:
// 'include') and the same adminError pattern as the other admin
// calls — no new auth mechanism.

export type UsageReportRow = {
  user_id: string;
  /** Week-start date (YYYY-MM-DD) in the user's timezone — the
   *  billing-anchored week this row covers. */
  week_start: string;
  minutes_used: number;
  jobs: number;
  topup_used: number;
};

export async function adminFetchUsageReport(userId?: string, date?: string): Promise<UsageReportRow[]> {
  const params = new URLSearchParams();
  if (userId) params.set('user_id', userId);
  if (date) params.set('date', date);
  const q = params.toString();
  const r = await fetch(`${API}/api/admin/usage/report${q ? `?${q}` : ''}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Usage report request failed (${r.status})`);
  return ((data as { rows?: UsageReportRow[] }).rows ?? []) as UsageReportRow[];
}

export type SafetyEvent = {
  id: string;
  user_id: string;
  project_id: string | null;
  limit_key: string;
  attempted_value: number | null;
  limit_value: number | null;
  created_at: string;
};

export async function adminFetchSafetyEvents(limitKey?: string, userId?: string): Promise<SafetyEvent[]> {
  const params = new URLSearchParams();
  if (limitKey) params.set('limit_key', limitKey);
  if (userId) params.set('user_id', userId);
  const q = params.toString();
  const r = await fetch(`${API}/api/admin/safety/events${q ? `?${q}` : ''}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Safety events request failed (${r.status})`);
  return ((data as { events?: SafetyEvent[] }).events ?? []) as SafetyEvent[];
}

export async function adminFetchUserSafetyEvents(userId: string): Promise<SafetyEvent[]> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/safety-events`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Safety events request failed (${r.status})`);
  return ((data as { events?: SafetyEvent[] }).events ?? []) as SafetyEvent[];
}

export type AbuseFlag = {
  id: string;
  user_id: string;
  reason: string;
  details: string | null;
  status: string;
  created_at: string;
};

export async function adminFetchAbuseFlags(): Promise<AbuseFlag[]> {
  const r = await fetch(`${API}/api/admin/abuse-flags`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Abuse flags request failed (${r.status})`);
  return ((data as { flags?: AbuseFlag[] }).flags ?? []) as AbuseFlag[];
}

export type AbuseFlagAction = 'review' | 'dismiss' | 'warn' | 'limit' | 'suspend';

export async function adminAbuseFlagAction(id: string, action: AbuseFlagAction, note = ''): Promise<AbuseFlag> {
  const r = await fetch(`${API}/api/admin/abuse-flags/${encodeURIComponent(id)}/action`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ action, note }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Abuse flag action failed (${r.status})`);
  return data as AbuseFlag;
}

export type UserOverrides = {
  weekly_minutes: number | null;
  safety_max_clips_per_day: number | null;
  reason: string | null;
};

export async function adminFetchUserOverrides(userId: string): Promise<UserOverrides> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/overrides`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Overrides request failed (${r.status})`);
  return data as UserOverrides;
}

export async function adminUpdateUserOverrides(
  userId: string,
  body: { weekly_minutes?: number | null; safety_max_clips_per_day?: number | null; reason: string },
): Promise<UserOverrides> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/overrides`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Overrides update failed (${r.status})`);
  return data as UserOverrides;
}

// --- Top-ups / Extra minutes (Task 3) ---------------------------------
// Every number comes from the server. GET /api/topups/packs returns
// the packs in the signed-in user's currency with an `eligible`
// flag; the buy button is built from that flag, never from a
// hardcoded plan check. Minutes are granted only by the Razorpay
// webhook — POST /api/topups/verify only confirms the checkout,
// then the page polls GET /api/usage until the new bucket appears.

/** One top-up pack in the user's currency (GET /api/topups/packs).
 *  `price_minor` is paise (INR) or cents (USD); `validity_days`
 *  is the expiry clock — it runs from the purchase date. */
export type TopupPackOffer = {
  id: string;
  name: string;
  minutes: number;
  price_minor: number;
  validity_days: number;
  is_active: boolean;
  sort_order: number;
};

export type TopupPacksResponse = {
  eligible: boolean;
  /** null when eligible. 'TOPUP_NOT_ALLOWED' for free plans,
   *  'coming_soon' when the user's currency (USD) is not live yet. */
  reason: string | null;
  currency: 'INR' | 'USD' | string;
  packs: TopupPackOffer[];
};

export async function fetchTopupPackOffers(): Promise<TopupPacksResponse> {
  return (await authenticatedFetch('/api/topups/packs')) as TopupPacksResponse;
}

export type TopupOrderResult = {
  order_id: string;
  razorpay_order_id: string;
  amount_minor: number;
  currency: string;
  key_id: string;
};

export async function createTopupOrder(packId: string): Promise<TopupOrderResult> {
  return (await authenticatedFetch('/api/topups/order', {
    method: 'POST',
    body: JSON.stringify({ pack_id: packId }),
  })) as TopupOrderResult;
}

export async function verifyTopupOrder(body: {
  razorpay_order_id: string;
  razorpay_payment_id: string;
  razorpay_signature: string;
}): Promise<{ detail: string }> {
  return (await authenticatedFetch('/api/topups/verify', {
    method: 'POST',
    body: JSON.stringify(body),
  })) as { detail: string };
}

// --- Admin: top-up packs, user buckets, grants, refunds, report -----
// All calls use the existing admin cookie session
// (credentials: 'include') and the same adminError pattern as the
// other admin calls — no new auth mechanism.

/** A top-up pack as the admin sees it (both currencies, inactive
 *  included). Prices are minor units (paise / cents). */
export type AdminTopupPack = {
  id: string;
  name: string;
  minutes: number;
  price_inr_paise: number;
  price_usd_cents: number;
  validity_days: number;
  is_active: boolean;
  sort_order: number;
};

export async function adminFetchTopupPacks(): Promise<AdminTopupPack[]> {
  const r = await fetch(`${API}/api/admin/topups/packs`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Top-up packs request failed (${r.status})`);
  return data as AdminTopupPack[];
}

export async function adminCreateTopupPack(body: {
  id?: string;
  name: string;
  minutes: number;
  price_inr_paise: number;
  price_usd_cents: number;
  validity_days?: number;
  is_active?: boolean;
  sort_order?: number;
}): Promise<AdminTopupPack> {
  const r = await fetch(`${API}/api/admin/topups/packs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Top-up pack create failed (${r.status})`);
  return data as AdminTopupPack;
}

export async function adminUpdateTopupPack(
  packId: string,
  patch: Partial<Pick<AdminTopupPack, 'name' | 'minutes' | 'price_inr_paise' | 'price_usd_cents' | 'validity_days' | 'is_active' | 'sort_order'>>,
): Promise<AdminTopupPack> {
  const r = await fetch(`${API}/api/admin/topups/packs/${encodeURIComponent(packId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Top-up pack update failed (${r.status})`);
  return data as AdminTopupPack;
}

export async function adminFetchUserBuckets(userId: string): Promise<MinuteBucket[]> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/buckets`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `User buckets request failed (${r.status})`);
  return ((data as { buckets?: MinuteBucket[] }).buckets ?? []) as MinuteBucket[];
}

export async function adminGrantMinutes(
  userId: string,
  body: { minutes: number; source: 'promo' | 'compensation'; expiry_days?: number; reason: string },
): Promise<MinuteBucket> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/grant-minutes`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Grant minutes failed (${r.status})`);
  return data as MinuteBucket;
}

export async function adminGrantUserTopup(
  userId: string,
  body: { minutes: number; expires_at: number; reason?: string },
): Promise<MinuteBucket> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/topup`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Grant top-up failed (${r.status})`);
  return data as MinuteBucket;
}

export async function adminRevokeMinutes(userId: string, body: { bucket_id: string; reason: string }): Promise<unknown> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/revoke-minutes`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Revoke minutes failed (${r.status})`);
  return data;
}

export async function adminAllowTopup(userId: string, allow: boolean, reason = ''): Promise<{ user_id: string; allow_topup: boolean }> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/allow-topup`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ allow, reason }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Allow top-up update failed (${r.status})`);
  return data as { user_id: string; allow_topup: boolean };
}

export async function adminTopupRefund(body: { order_id?: string; bucket_id?: string; reason: string }): Promise<unknown> {
  const r = await fetch(`${API}/api/admin/topups/refund`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Top-up refund failed (${r.status})`);
  return data;
}

export type TopupReport = {
  /** Revenue by currency, minor units (INR paise / USD cents) —
   *  never summed across currencies. */
  revenue: Record<string, number>;
  minutes_sold: number;
  minutes_used: number;
  minutes_expired: number;
  per_pack: { pack_id: string; currency: string; orders: number; minutes_sold: number; revenue_minor: number }[];
  bonus_granted: Record<string, number>;
};

export async function adminFetchTopupReport(): Promise<TopupReport> {
  const r = await fetch(`${API}/api/admin/topups/report`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Top-up report request failed (${r.status})`);
  return data as TopupReport;
}

export type TopupSettings = {
  refund_window_days: number;
  usd_enabled: boolean;
  allow_topup_count?: number;
};

export async function adminFetchTopupSettings(): Promise<TopupSettings> {
  const r = await fetch(`${API}/api/admin/topups/settings`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Top-up settings request failed (${r.status})`);
  return data as TopupSettings;
}

export async function adminUpdateTopupSettings(patch: Partial<Pick<TopupSettings, 'refund_window_days' | 'usd_enabled'>>): Promise<TopupSettings> {
  const r = await fetch(`${API}/api/admin/topups/settings`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Top-up settings update failed (${r.status})`);
  return data as TopupSettings;
}

export async function adminExpireTopupBuckets(): Promise<{ expired?: number; warned?: number; detail?: string } & Record<string, unknown>> {
  const r = await fetch(`${API}/api/admin/topups/expire`, {
    method: 'POST',
    credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Expire buckets failed (${r.status})`);
  return data as { expired?: number; warned?: number; detail?: string } & Record<string, unknown>;
}
