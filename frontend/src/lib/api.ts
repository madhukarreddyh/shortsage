const API = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export type Plan = {
  slug: string; name: string; price_inr: number; price_usd: number;
  yearly_discount_pct: number; yearly_price_inr: number | null; yearly_price_usd: number | null;
  yearly_enabled: boolean; yearly_total_inr: number; yearly_total_usd: number;
  yearly_monthly_inr: number; yearly_monthly_usd: number;
  minutes_monthly: number; clips_per_month: number; clips_per_video: number;
  max_duration_min: number; max_file_mb: number; storage_gb: number;
  retention_days: number | null; retention_options: (number | null)[];
  quality: string; watermark: boolean;
  translation: boolean; seats: number; enabled: boolean; features: string[];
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

/** Export quality label. quality is the plan's MAX resolution: 4K is a max,
 *  never forced — a clip renders at source resolution when the source is
 *  lower, and is never upscaled beyond the source. */
export function qualityLabel(quality: string): string {
  switch (quality) {
    case '720x1280': return '720p (720x1280)';
    case '1080x1920': return '1080p (1080x1920)';
    case '2160x3840': return 'up to 4K (2160x3840)';
    default: return quality;
  }
}

export const QUALITY_OPTIONS = [
  { value: '720x1280', label: '720p (720x1280)' },
  { value: '1080x1920', label: '1080p (1080x1920)' },
  { value: '2160x3840', label: 'up to 4K (2160x3840)' },
];

export async function fetchPlans(): Promise<Plan[]> {
  // No-store: pricing must always reflect the admin-edited store immediately,
  // never a stale cached copy (a stale cache once hid the features field).
  const r = await fetch(`${API}/api/plans`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Plans request failed: ${r.status}`);
  return r.json() as Promise<Plan[]>;
}

export type AuthResult = { ok: boolean; detail: string; status: number; retry_after: number | null; data: unknown };

/** Error from an authenticated API call. `status` is the HTTP
 *  status (401 = session dead — the page sends the user to /login). */
export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

function errorDetail(data: unknown, fallback: string): string {
  return String((data as { detail?: string }).detail ?? fallback);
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
    throw new ApiError(401, errorDetail(data, 'Your session expired. Sign in again.'));
  }
  if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Request failed (${r.status})`));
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
// The admin signs in once with email + password; the server returns a
// signed 24-hour session token, kept in sessionStorage (gone when the
// tab closes). Every admin API call sends the typed token when one is
// given, else the stored session token — so after logging in, the
// /handrika pages work without pasting the token on each page.
const ADMIN_SESSION_KEY = 'shortsage-admin';

export function getAdminSession(): { token: string; email: string } | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.sessionStorage.getItem(ADMIN_SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { token?: string; email?: string };
    if (!parsed.token) return null;
    return { token: parsed.token, email: parsed.email ?? '' };
  } catch {
    return null;
  }
}

export function setAdminSession(token: string, email: string): void {
  if (typeof window === 'undefined') return;
  window.sessionStorage.setItem(ADMIN_SESSION_KEY, JSON.stringify({ token, email }));
}

export function clearAdminSession(): void {
  if (typeof window === 'undefined') return;
  window.sessionStorage.removeItem(ADMIN_SESSION_KEY);
}

export function resolveAdminToken(token: string): string {
  const typed = (token || '').trim();
  if (typed) return typed;
  return getAdminSession()?.token ?? '';
}

export async function adminLogin(email: string, password: string): Promise<{ token: string; email: string; expires_in: number }> {
  const r = await fetch(`${API}/api/admin/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin login failed (${r.status})`));
  return data as { token: string; email: string; expires_in: number };
}

export async function adminMe(token: string): Promise<{ email: string | null; via: string }> {
  const r = await fetch(`${API}/api/admin/me`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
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

export async function adminGetAuthMethods(token: string): Promise<AuthMethods> {
  const r = await fetch(`${API}/api/admin/auth-methods`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Auth methods request failed (${r.status})`));
  return data as AuthMethods;
}

export async function adminUpdateAuthMethods(token: string, patch: Partial<AuthMethods>): Promise<AuthMethods> {
  const r = await fetch(`${API}/api/admin/auth-methods`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Auth methods update failed (${r.status})`));
  return data as AuthMethods;
}

// --- Admin (X-Admin-Token; server returns 401 without it, 501 if unset) ---
export async function adminFetchPlans(token: string): Promise<Plan[]> {
  const r = await fetch(`${API}/api/admin/plans`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin plans request failed (${r.status})`));
  return data as Plan[];
}

export async function adminUpdatePlan(token: string, slug: string, patch: Record<string, unknown>): Promise<Plan> {
  const r = await fetch(`${API}/api/admin/plans/${slug}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update failed (${r.status})`));
  return data as Plan;
}

export async function adminCreatePlan(token: string, body: Record<string, unknown>): Promise<Plan> {
  const r = await fetch(`${API}/api/admin/plans`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Create failed (${r.status})`));
  return data as Plan;
}

export async function adminDeletePlan(token: string, slug: string): Promise<Plan> {
  const r = await fetch(`${API}/api/admin/plans/${slug}`, {
    method: 'DELETE', headers: { 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminFetchStorageOverview(token: string): Promise<AdminStorageOverview> {
  const r = await fetch(`${API}/api/admin/storage/overview`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Storage overview request failed (${r.status})`));
  return data as AdminStorageOverview;
}

export async function adminGetSmtp(token: string): Promise<{ smtp_host: string; smtp_port: number; smtp_user: string; smtp_from: string; smtp_use_tls: boolean; smtp_configured: boolean }> {
  const r = await fetch(`${API}/api/admin/smtp`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `SMTP settings request failed (${r.status})`));
  return data as { smtp_host: string; smtp_port: number; smtp_user: string; smtp_from: string; smtp_use_tls: boolean; smtp_configured: boolean };
}

export async function adminUpdateSmtp(token: string, patch: Record<string, unknown>): Promise<unknown> {
  const r = await fetch(`${API}/api/admin/smtp`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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
export type HighlightClip = { start: number; end: number; title: string; reason?: string; score?: number | null; score_reason?: string; clamped?: boolean };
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
// Starter — English only; Creator — EN/HI/TE; Studio Pro / Enterprise — all.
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
  face_center_x?: number | null;
  face_found?: boolean;
  order?: number | null;
  trimmed?: boolean;
  trimmed_from?: { start: number; end: number } | null;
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
// account, connected in Settings). The admin token is the fallback for
// the channel the admin connected. The server decides; the client sends
// both credentials when it has them.
export async function youtubePublishStatus(): Promise<{ connected: boolean; channel_title: string; client_configured: boolean }> {
  const r = await fetch(`${API}/api/publish/youtube/status`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error('Could not check YouTube status.');
  return data as { connected: boolean; channel_title: string; client_configured: boolean };
}

export async function publishClipToYoutube(
  clipId: string,
  body: { title?: string; description?: string; privacy?: string },
): Promise<{ video_id: string; url: string; title: string; privacy: string }> {
  const { authHeaders } = await import('./auth');
  const headers: Record<string, string> = { 'Content-Type': 'application/json', ...authHeaders() };
  const adminToken = getAdminSession()?.token ?? '';
  if (adminToken) headers['X-Admin-Token'] = adminToken;
  if (!headers.Authorization && !adminToken) {
    throw new Error('Sign in first — publishing uploads to your own connected YouTube account (connect it in Settings).');
  }
  const r = await fetch(`${API}/api/clips/${clipId}/publish/youtube`, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Publish failed (${r.status})`));
  return data as { video_id: string; url: string; title: string; privacy: string };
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

// --- AI highlight settings (admin) ---
export type AiSettings = { configured: boolean; openrouter_configured: boolean; custom_providers: number; model: string };

export async function fetchAiSettings(token?: string): Promise<AiSettings> {
  const r = await fetch(`${API}/api/admin/ai`, { headers: { 'X-Admin-Token': resolveAdminToken(token ?? '') }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load AI settings (${r.status})`));
  return data as AiSettings;
}

export async function adminUpdateAi(token: string, body: { api_key?: string; openrouter_api_key?: string }): Promise<{ detail: string; configured: boolean }> {
  const r = await fetch(`${API}/api/admin/ai`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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

async function customAiRequest(token: string, path: string, method: string, body?: unknown): Promise<Record<string, unknown>> {
  const r = await fetch(`${API}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({})) as Record<string, unknown>;
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Request failed (${r.status})`));
  return data;
}

export async function fetchCustomAiProviders(token: string): Promise<CustomAiProvider[]> {
  const data = await customAiRequest(token, '/api/admin/ai/custom', 'GET');
  return (data.providers ?? []) as CustomAiProvider[];
}

export async function addCustomAiProvider(token: string, body: CustomAiProviderInput): Promise<CustomAiProvider> {
  const data = await customAiRequest(token, '/api/admin/ai/custom', 'POST', body);
  return data.provider as CustomAiProvider;
}

export async function updateCustomAiProvider(token: string, id: string, body: Partial<CustomAiProviderInput>): Promise<CustomAiProvider> {
  const data = await customAiRequest(token, `/api/admin/ai/custom/${id}`, 'PATCH', body);
  return data.provider as CustomAiProvider;
}

export async function deleteCustomAiProvider(token: string, id: string): Promise<void> {
  await customAiRequest(token, `/api/admin/ai/custom/${id}`, 'DELETE');
}

export async function reorderCustomAiProviders(token: string, ids: string[]): Promise<CustomAiProvider[]> {
  const data = await customAiRequest(token, '/api/admin/ai/custom/reorder', 'POST', { ids });
  return (data.providers ?? []) as CustomAiProvider[];
}

export async function testCustomAiProvider(token: string, id: string): Promise<{ ok: boolean; detail: string; status_code: number | null }> {
  const data = await customAiRequest(token, `/api/admin/ai/custom/${id}/test`, 'POST', {});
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

export async function fetchTurnstileSettings(token: string): Promise<TurnstileSettings> {
  const r = await fetch(`${API}/api/admin/security/turnstile`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load Turnstile settings (${r.status})`));
  return data as TurnstileSettings;
}

export async function adminUpdateTurnstile(token: string, body: { site_key?: string; secret_key?: string; enabled?: boolean }): Promise<{ detail: string; configured: boolean; enabled: boolean }> {
  const r = await fetch(`${API}/api/admin/security/turnstile`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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
export async function fetchAlertsSettings(token: string): Promise<AlertsSettings> {
  const r = await fetch(`${API}/api/admin/alerts`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load webhook alert settings (${r.status})`));
  return data as AlertsSettings;
}

export async function adminUpdateAlerts(token: string, body: { webhook_url?: string; enabled?: boolean }): Promise<{ detail: string; configured: boolean; enabled: boolean; url_hint: string | null }> {
  const r = await fetch(`${API}/api/admin/alerts`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save the webhook URL (${r.status})`));
  return data as { detail: string; configured: boolean; enabled: boolean; url_hint: string | null };
}

/** Send ONE test ping and report the honest delivery status. A 409
 *  means no webhook URL is configured (or alerts are off). */
export async function adminTestAlerts(token: string): Promise<AlertsTestResult> {
  const r = await fetch(`${API}/api/admin/alerts/test`, {
    method: 'POST',
    headers: { 'X-Admin-Token': resolveAdminToken(token) },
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
  token: string,
  links: Partial<SocialLinks>,
): Promise<SocialLinks> {
  const r = await fetch(`${API}/api/admin/social-links`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminListPages(token: string): Promise<CustomPage[]> {
  const r = await fetch(`${API}/api/admin/pages`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load pages (${r.status})`));
  return ((data as { pages?: CustomPage[] }).pages ?? []) as CustomPage[];
}

export async function adminCreatePage(token: string, body: { slug: string; title: string; content: string; visible?: boolean }): Promise<CustomPage> {
  const r = await fetch(`${API}/api/admin/pages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Create failed (${r.status})`));
  return data as CustomPage;
}

export async function adminUpdatePage(token: string, slug: string, body: { title?: string; content?: string; visible?: boolean }): Promise<CustomPage> {
  const r = await fetch(`${API}/api/admin/pages/${encodeURIComponent(slug)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Save failed (${r.status})`));
  return data as CustomPage;
}

export async function adminDeletePage(token: string, slug: string): Promise<void> {
  const r = await fetch(`${API}/api/admin/pages/${encodeURIComponent(slug)}`, {
    method: 'DELETE',
    headers: { 'X-Admin-Token': resolveAdminToken(token) },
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

export async function fetchAnticheatSettings(token: string): Promise<{ auto_ban_after_blocks: number; min: number; max: number }> {
  const r = await fetch(`${API}/api/admin/anticheat/settings`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load anti-cheat settings (${r.status})`));
  return data as { auto_ban_after_blocks: number; min: number; max: number };
}

export async function adminUpdateAnticheatSettings(token: string, autoBanAfterBlocks: number): Promise<{ auto_ban_after_blocks: number }> {
  const r = await fetch(`${API}/api/admin/anticheat/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify({ auto_ban_after_blocks: autoBanAfterBlocks }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save anti-cheat settings (${r.status})`));
  return data as { auto_ban_after_blocks: number };
}

export async function fetchAnticheat(token: string): Promise<AnticheatSummary> {
  const r = await fetch(`${API}/api/admin/anticheat`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load anti-cheat (${r.status})`));
  return data as AnticheatSummary;
}

export async function fetchAnticheatEvents(token: string, limit = 50): Promise<AnticheatEvent[]> {
  const r = await fetch(`${API}/api/admin/anticheat/events?limit=${limit}`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load events (${r.status})`));
  return ((data as { events?: AnticheatEvent[] }).events ?? []) as AnticheatEvent[];
}

export async function adminUnblockIdentity(token: string, identity: string): Promise<string> {
  const r = await fetch(`${API}/api/admin/anticheat/unblock`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify({ identity }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Unblock failed (${r.status})`));
  return String((data as { detail?: string }).detail ?? 'Unblocked.');
}

// --- Instagram + Facebook publishing (Opus-style) ---
// Same admin rule as YouTube: publishing posts to the user's public
// accounts, so the call sends the admin session token when one is
// signed in on this browser, and fails honestly otherwise.
export type InstagramAccount = { user_fbid: string; username: string; is_professional: boolean };

export async function instagramAccounts(): Promise<{ connected: boolean; accounts: InstagramAccount[] }> {
  const r = await fetch(`${API}/api/publish/instagram/accounts`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error('Could not check Instagram accounts.');
  return data as { connected: boolean; accounts: InstagramAccount[] };
}

export async function publishClipToInstagram(
  clipId: string,
  body: { account_id: string; caption?: string },
): Promise<{ ok: boolean; url: string; username: string; post_id: string }> {
  const token = getAdminSession()?.token ?? '';
  if (!token) throw new Error('Sign in as admin first — publishing uses the linked Instagram account.');
  const r = await fetch(`${API}/api/clips/${clipId}/publish/instagram`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': token },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Publish failed (${r.status})`));
  return data as { ok: boolean; url: string; username: string; post_id: string };
}

export async function facebookStatus(): Promise<{ connected: boolean; name: string; pages: { id: string; name: string }[] }> {
  const r = await fetch(`${API}/api/publish/facebook/status`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error('Could not check Facebook status.');
  return data as { connected: boolean; name: string; pages: { id: string; name: string }[] };
}

export async function publishClipToFacebook(
  clipId: string,
  body: { destination: string; caption?: string },
): Promise<{ ok: boolean; url: string; post_id: string; state: string; destination: string; processing: boolean }> {
  const token = getAdminSession()?.token ?? '';
  if (!token) throw new Error('Sign in as admin first — publishing uses the linked Facebook account.');
  const r = await fetch(`${API}/api/clips/${clipId}/publish/facebook`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': token },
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
  const r = await fetch(`${API}/api/publish/tiktok/status`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error('Could not check TikTok status.');
  return data as TiktokStatus;
}

export async function publishClipToTiktok(
  clipId: string,
  body: { title?: string; privacy?: string },
): Promise<{ publish_id: string; status: string; post_id: string; url: string; title: string; privacy: string }> {
  const token = getAdminSession()?.token ?? '';
  if (!token) throw new Error('Sign in as admin first — publishing uses the connected TikTok account.');
  const r = await fetch(`${API}/api/clips/${clipId}/publish/tiktok`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': token },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Publish failed (${r.status})`));
  return data as { publish_id: string; status: string; post_id: string; url: string; title: string; privacy: string };
}

export async function adminSetTiktokClient(token: string, body: { client_key: string; client_secret: string }): Promise<{ client_key: string }> {
  const r = await fetch(`${API}/api/admin/publish/tiktok/client`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save the TikTok client (${r.status})`));
  return data as { client_key: string };
}

export async function tiktokAuthUrl(token: string): Promise<string> {
  const r = await fetch(`${API}/api/publish/tiktok/auth-url`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not get the TikTok sign-in link (${r.status})`));
  return String((data as { auth_url: string }).auth_url ?? '');
}

export async function tiktokExchange(token: string, code: string): Promise<{ connected: boolean; account_name: string }> {
  const r = await fetch(`${API}/api/publish/tiktok/exchange`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify({ code }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `TikTok sign-in failed (${r.status})`));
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

export async function applyReferral(code: string, refereeEmail: string): Promise<string> {
  const data = (await authenticatedFetch('/api/referrals/apply', {
    method: 'POST',
    body: JSON.stringify({ code, referee_email: refereeEmail, device_id: (await import('./device')).getDeviceId() }),
  })) as { detail?: string };
  return String(data.detail ?? 'Referral recorded.');
}

export async function adminFetchReferrals(token: string): Promise<{ settings: ReferralSettings; users: { email: string; code: string; disabled: boolean; count: number; earned_credits: number; earned_minutes: number }[]; records: { id: string; referrer_email: string; referee_email: string; code: string; status: string; created_at: number; rewarded_at: number | null; upgrade_bonus_paid: boolean }[] }> {
  const r = await fetch(`${API}/api/admin/referrals`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin referrals request failed (${r.status})`));
  return data as never;
}

export async function adminUpdateReferrals(token: string, patch: Record<string, unknown>): Promise<ReferralSettings> {
  const r = await fetch(`${API}/api/admin/referrals`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update failed (${r.status})`));
  return data as ReferralSettings;
}

export async function adminSetReferralCode(token: string, code: string, disabled: boolean): Promise<string> {
  const r = await fetch(`${API}/api/admin/referrals/${disabled ? 'disable' : 'enable'}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminFetchDevices(token: string): Promise<{ bindings: { device_id: string; user_email: string; user_agent_hash: string; bound_at: number }[]; pending_unbind_requests: MyDevices['unbind_requests']; all_unbind_requests: MyDevices['unbind_requests']; audit_tail: { event: string; device_id: string | null; email: string | null; detail: string; at: number }[] }> {
  const r = await fetch(`${API}/api/admin/devices`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin devices request failed (${r.status})`));
  return data as never;
}

export async function adminUnbindDevice(token: string, userId: string): Promise<string> {
  const r = await fetch(`${API}/api/admin/devices/${encodeURIComponent(userId)}/unbind`, {
    method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminFetchCaptionLanguages(token: string): Promise<CaptionLanguage[]> {
  const r = await fetch(`${API}/api/admin/captions/languages`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin caption languages request failed (${r.status})`));
  return data as CaptionLanguage[];
}

export async function adminAddCaptionLanguage(token: string, body: Record<string, unknown>): Promise<CaptionLanguage> {
  const r = await fetch(`${API}/api/admin/captions/languages`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Add language failed (${r.status})`));
  return data as CaptionLanguage;
}

export async function adminUpdateCaptionLanguage(token: string, code: string, patch: Record<string, unknown>): Promise<CaptionLanguage> {
  const r = await fetch(`${API}/api/admin/captions/languages/${encodeURIComponent(code)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update language failed (${r.status})`));
  return data as CaptionLanguage;
}

export async function adminDeleteCaptionLanguage(token: string, code: string): Promise<string> {
  const r = await fetch(`${API}/api/admin/captions/languages/${encodeURIComponent(code)}`, {
    method: 'DELETE', headers: { 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminFetchRatios(token: string): Promise<VideoRatio[]> {
  const r = await fetch(`${API}/api/admin/ratios`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin ratios request failed (${r.status})`));
  return data as VideoRatio[];
}

export async function adminUpdateRatio(token: string, ratioId: string, patch: Record<string, unknown>): Promise<VideoRatio> {
  const r = await fetch(`${API}/api/admin/ratios/${encodeURIComponent(ratioId)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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

/** Watermark is forced ON for Starter + Creator, OFF for Studio Pro + Enterprise. */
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

export async function adminFetchWatermark(token: string): Promise<WatermarkSettings> {
  const r = await fetch(`${API}/api/admin/watermark`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin watermark request failed (${r.status})`));
  return data as WatermarkSettings;
}

export async function adminUpdateWatermark(token: string, patch: Record<string, unknown>): Promise<WatermarkSettings> {
  const r = await fetch(`${API}/api/admin/watermark`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Watermark update failed (${r.status})`));
  return data as WatermarkSettings;
}

export async function adminSetUserCountry(token: string, userId: string, country: string): Promise<UserCountry & { audit: unknown[] }> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(userId)}/country`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminFetchRateLimits(token: string): Promise<RateLimitsConfig> {
  const r = await fetch(`${API}/api/admin/rate-limits`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Rate limits request failed (${r.status})`));
  return data as RateLimitsConfig;
}

export async function adminUpdateRateLimits(token: string, patch: { rules: Record<string, Record<string, unknown>> }): Promise<RateLimitsConfig> {
  const r = await fetch(`${API}/api/admin/rate-limits`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Rate limits update failed (${r.status})`));
  return data as RateLimitsConfig;
}

export async function adminResetRateLimits(token: string): Promise<string> {
  const r = await fetch(`${API}/api/admin/rate-limits/reset`, {
    method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) },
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
      let data: { detail?: string } = {};
      try { data = JSON.parse(xhr.responseText) as { detail?: string }; } catch { /* keep {} */ }
      if (xhr.status === 429) {
        reject(new ApiError(429, String(data.detail ?? 'Too many uploads — try again later.')));
        return;
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(new ApiError(xhr.status, String(data.detail ?? `Upload failed (${xhr.status})`)));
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

export async function adminFetchMaintenance(token: string): Promise<MaintenanceSettings> {
  const r = await fetch(`${API}/api/admin/maintenance`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Maintenance request failed (${r.status})`));
  return data as MaintenanceSettings;
}

export async function adminUpdateMaintenance(token: string, patch: Record<string, unknown>): Promise<MaintenanceSettings> {
  const r = await fetch(`${API}/api/admin/maintenance`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Maintenance update failed (${r.status})`));
  return data as MaintenanceSettings;
}

export async function adminBeginUpdate(token: string): Promise<MaintenanceSettings> {
  const r = await fetch(`${API}/api/admin/maintenance/begin-update`, { method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Begin update failed (${r.status})`));
  return data as MaintenanceSettings;
}

export async function adminEndUpdate(token: string): Promise<MaintenanceSettings> {
  const r = await fetch(`${API}/api/admin/maintenance/end-update`, { method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `End update failed (${r.status})`));
  return data as MaintenanceSettings;
}

// --- Emergency lockdown + intrusion alarm ------------------------------------
export type EmergencyStatus = {
  lockdown: boolean;
  reason: string | null;
  triggered_by: string | null;
  triggered_at: number | null;
  paused_jobs: number;
  detail: string;
};

export type SecurityEvent = {
  id: string;
  type: string;
  ip: string;
  detail: string;
  auto_locked: boolean;
  at: number;
};

export type EmergencySettings = {
  lockdown: boolean;
  reason: string | null;
  triggered_by: string | null;
  triggered_at: number | null;
  auto_lockdown: Record<string, boolean>;
  known_admin_ips: string[];
  events: SecurityEvent[];
  paused_jobs: number;
};

/** Public status — never blocked by lockdown itself. Returns null when
 *  the backend cannot be reached (banner stays hidden, never alarming). */
export async function fetchEmergencyStatus(): Promise<EmergencyStatus | null> {
  try {
    const r = await fetch(`${API}/api/emergency/status`, { cache: 'no-store' });
    if (!r.ok) return null;
    return (await r.json()) as EmergencyStatus;
  } catch {
    return null;
  }
}

function emergencyError(data: unknown, fallback: string): Error {
  return new Error(String((data as { detail?: string }).detail ?? fallback));
}

export async function adminFetchEmergency(token: string): Promise<EmergencySettings> {
  const r = await fetch(`${API}/api/admin/emergency`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw emergencyError(data, `Emergency request failed (${r.status})`);
  return data as EmergencySettings;
}

export async function adminLockdown(token: string, reason?: string): Promise<EmergencySettings> {
  const r = await fetch(`${API}/api/admin/emergency/lockdown`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify({ reason: reason || undefined }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw emergencyError(data, `Lockdown failed (${r.status})`);
  return data as EmergencySettings;
}

export async function adminUnlock(token: string): Promise<EmergencySettings> {
  const r = await fetch(`${API}/api/admin/emergency/unlock`, { method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw emergencyError(data, `Unlock failed (${r.status})`);
  return data as EmergencySettings;
}

export async function adminUpdateEmergency(token: string, patch: Record<string, unknown>): Promise<EmergencySettings> {
  const r = await fetch(`${API}/api/admin/emergency`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw emergencyError(data, `Emergency update failed (${r.status})`);
  return data as EmergencySettings;
}

export async function adminEmergencyEvents(token: string, limit = 100): Promise<SecurityEvent[]> {
  const r = await fetch(`${API}/api/admin/emergency/events?limit=${limit}`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw emergencyError(data, `Event log failed (${r.status})`);
  return (data as { events: SecurityEvent[] }).events ?? [];
}

/** Remove one IP from the known-admin-IP list. The next valid admin
 *  credential from that IP is treated as new again. 404 when the IP
 *  was never known. */
export async function adminDeleteKnownIp(token: string, ip: string): Promise<{ detail: string; known_admin_ips: string[] }> {
  const r = await fetch(`${API}/api/admin/emergency/known-ips/${encodeURIComponent(ip)}`, {
    method: 'DELETE', headers: { 'X-Admin-Token': resolveAdminToken(token) },
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw emergencyError(data, `Remove known IP failed (${r.status})`);
  return data as { detail: string; known_admin_ips: string[] };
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
};

export type PaymentGatewayInfo = {
  gateway: string;
  name: string;
  currencies: string[];
  configured: boolean;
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

export async function adminListCredits(token: string): Promise<CreditBalance[]> {
  const r = await fetch(`${API}/api/admin/credits`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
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
  token: string,
  opts: { limit?: number; offset?: number; search?: string } = {},
): Promise<AdminUsersResponse> {
  const params = new URLSearchParams();
  if (opts.limit !== undefined) params.set('limit', String(opts.limit));
  if (opts.offset !== undefined) params.set('offset', String(opts.offset));
  if (opts.search) params.set('search', opts.search);
  const q = params.toString();
  const r = await fetch(`${API}/api/admin/users${q ? `?${q}` : ''}`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Users request failed (${r.status})`);
  return data as AdminUsersResponse;
}

/** Ban a user (Part 6). The reason is required server-side — the
 *  call fails with 422 without one, so the admin page always asks
 *  for it first. */
export async function adminBanUser(token: string, email: string, reason: string): Promise<{ email: string; banned: boolean; reason: string }> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(email)}/ban`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify({ reason }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Ban failed (${r.status})`);
  return data as { email: string; banned: boolean; reason: string };
}

/** Lift a user's ban (Part 6). Unbanning restores the account fully
 *  — login and API calls work again immediately. */
export async function adminUnbanUser(token: string, email: string): Promise<{ email: string; banned: boolean; detail: string }> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(email)}/unban`, {
    method: 'POST',
    headers: { 'X-Admin-Token': resolveAdminToken(token) },
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Unban failed (${r.status})`);
  return data as { email: string; banned: boolean; detail: string };
}

export async function adminGetCredits(
  token: string, email: string,
): Promise<{ balance: CreditBalance; ledger: { ts: number; kind: string; minutes: number; clips: number; reason: string }[] }> {
  const r = await fetch(`${API}/api/admin/credits/${encodeURIComponent(email)}`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Credits request failed (${r.status})`);
  return data as { balance: CreditBalance; ledger: { ts: number; kind: string; minutes: number; clips: number; reason: string }[] };
}

export async function adminGrantCredits(
  token: string, body: { email: string; minutes: number; clips: number; reason?: string },
): Promise<CreditBalance> {
  const r = await fetch(`${API}/api/admin/credits/grant`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Grant failed (${r.status})`);
  return data as CreditBalance;
}

export async function adminAdjustCredits(
  token: string, body: { email: string; minutes_delta: number; clips_delta: number; reason?: string },
): Promise<CreditBalance> {
  const r = await fetch(`${API}/api/admin/credits/adjust`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminListSubscriptions(token: string): Promise<AdminSubscription[]> {
  const r = await fetch(`${API}/api/admin/subscriptions`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Subscriptions request failed (${r.status})`);
  return (data as { subscriptions: AdminSubscription[] }).subscriptions ?? [];
}

export async function adminSetUserPlan(
  token: string, email: string, body: { plan_slug: string; billing?: string },
): Promise<AdminSubscription> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(email)}/plan`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Set plan failed (${r.status})`);
  return data as AdminSubscription;
}

export async function adminCancelUserPlan(token: string, email: string): Promise<AdminSubscription> {
  const r = await fetch(`${API}/api/admin/users/${encodeURIComponent(email)}/cancel`, {
    method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminFetchGatewayBalances(token: string): Promise<GatewayBalance[]> {
  const r = await fetch(`${API}/api/admin/payments/balances`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Balances request failed (${r.status})`);
  return (data as { balances: GatewayBalance[] }).balances ?? [];
}

export async function adminListGateways(token: string): Promise<PaymentGatewayInfo[]> {
  const r = await fetch(`${API}/api/admin/payments/gateways`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Gateways request failed (${r.status})`);
  return data as PaymentGatewayInfo[];
}

export async function adminSetGatewayKeys(
  token: string, gateway: string, body: Record<string, string>,
): Promise<{ ok: boolean; gateway: string; configured: boolean }> {
  const r = await fetch(`${API}/api/admin/payments/gateways/${gateway}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Save keys failed (${r.status})`);
  return data as { ok: boolean; gateway: string; configured: boolean };
}

export async function adminGetGatewayPriority(
  token: string,
): Promise<{ order: string[]; default: string[] }> {
  const r = await fetch(`${API}/api/admin/payments/priority`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Priority request failed (${r.status})`);
  return data as { order: string[]; default: string[] };
}

export async function adminSetGatewayPriority(
  token: string, order: string[],
): Promise<{ ok: boolean; order: string[] }> {
  const r = await fetch(`${API}/api/admin/payments/priority`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify({ order }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Save priority failed (${r.status})`);
  return data as { ok: boolean; order: string[] };
}

export async function adminListOrders(token: string): Promise<PaymentOrderResult['order'][]> {
  const r = await fetch(`${API}/api/admin/payments/orders`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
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

export async function adminListAudit(token: string, limit = 100): Promise<PaymentAuditEvent[]> {
  const r = await fetch(`${API}/api/admin/payments/audit?limit=${limit}`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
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
export async function fetchAdminAudit(token: string, limit = 200, source?: string): Promise<AdminAuditEvent[]> {
  const q = new URLSearchParams({ limit: String(limit) });
  if (source && source !== 'all') q.set('source', source);
  const r = await fetch(`${API}/api/admin/audit?${q.toString()}`, { headers: { 'X-Admin-Token': resolveAdminToken(token) }, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Audit request failed (${r.status})`);
  return (data as { events: AdminAuditEvent[] }).events ?? [];
}

export async function adminRefundOrder(
  token: string, orderId: string, reason?: string,
): Promise<{ ok: boolean; order: PaymentOrderResult['order']; refunded: boolean }> {
  const r = await fetch(`${API}/api/admin/payments/orders/${encodeURIComponent(orderId)}/refund`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify({ reason: reason || '' }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Refund failed (${r.status})`);
  return data as { ok: boolean; order: PaymentOrderResult['order']; refunded: boolean };
}

export async function adminListFlags(token: string): Promise<FeatureFlags> {
  const r = await fetch(`${API}/api/admin/flags`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Flags request failed (${r.status})`);
  return (data as { flags: FeatureFlags }).flags;
}

export async function adminSetFlags(token: string, flags: FeatureFlags): Promise<FeatureFlags> {
  const r = await fetch(`${API}/api/admin/flags`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify({ flags }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Flags update failed (${r.status})`);
  return (data as { flags: FeatureFlags }).flags;
}

export async function adminListVersions(token: string): Promise<VersionEntry[]> {
  const r = await fetch(`${API}/api/admin/versions`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Versions request failed (${r.status})`);
  return (data as { entries: VersionEntry[] }).entries ?? [];
}

export async function adminRollback(token: string, snapshotId: string): Promise<RollbackResult> {
  const r = await fetch(`${API}/api/admin/versions/${encodeURIComponent(snapshotId)}/rollback`, {
    method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminFetchNotifications(token: string): Promise<NotificationItem[]> {
  const r = await fetch(`${API}/api/admin/notifications`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Admin notifications request failed (${r.status})`);
  return (data as { notifications: NotificationItem[] }).notifications ?? [];
}

export async function adminMarkNotificationRead(token: string, id: string): Promise<void> {
  const r = await fetch(`${API}/api/admin/notifications/${encodeURIComponent(id)}/read`, {
    method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) },
  });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw adminError(data, `Mark read failed (${r.status})`);
  }
}

export async function adminMarkAllNotificationsRead(token: string): Promise<number> {
  const r = await fetch(`${API}/api/admin/notifications/read-all`, {
    method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) },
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
  token: string,
  body: { audience: string; type?: string; title: string; body: string; link?: string | null },
): Promise<BroadcastResult> {
  const r = await fetch(`${API}/api/admin/notifications/broadcast`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminListBetaFeatures(token: string): Promise<BetaFeature[]> {
  const r = await fetch(`${API}/api/admin/beta-features`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Beta features request failed (${r.status})`);
  return (data as { features: BetaFeature[] }).features ?? [];
}

export async function adminCreateBetaFeature(
  token: string,
  body: { name: string; description?: string; enabled?: boolean; free_rollout_percent?: number; paid_rollout_percent?: number },
): Promise<BetaFeature> {
  const r = await fetch(`${API}/api/admin/beta-features`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Create beta feature failed (${r.status})`);
  return (data as { feature: BetaFeature }).feature;
}

export async function adminUpdateBetaFeature(
  token: string,
  id: string,
  body: { name?: string; description?: string; enabled?: boolean; free_rollout_percent?: number; paid_rollout_percent?: number },
): Promise<BetaFeature> {
  const r = await fetch(`${API}/api/admin/beta-features/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Update beta feature failed (${r.status})`);
  return (data as { feature: BetaFeature }).feature;
}

export async function adminDeleteBetaFeature(token: string, id: string): Promise<void> {
  const r = await fetch(`${API}/api/admin/beta-features/${encodeURIComponent(id)}`, {
    method: 'DELETE', headers: { 'X-Admin-Token': resolveAdminToken(token) },
  });
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    throw adminError(data, `Delete beta feature failed (${r.status})`);
  }
}

export async function adminReleaseBetaFeature(token: string, id: string): Promise<BetaFeature> {
  const r = await fetch(`${API}/api/admin/beta-features/${encodeURIComponent(id)}/release`, {
    method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) },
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

export async function adminFetchLiveWatch(token: string): Promise<{
  sessions: LiveWatchSession[]; active_count: number;
  quota: { total_units: number; by_method: Record<string, number> };
  quota_stop_at: number; settings: LiveWatchSettings; feature_id: string | null;
}> {
  const r = await fetch(`${API}/api/admin/live-watch`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Live Watch request failed (${r.status})`);
  return data as {
    sessions: LiveWatchSession[]; active_count: number;
    quota: { total_units: number; by_method: Record<string, number> };
    quota_stop_at: number; settings: LiveWatchSettings; feature_id: string | null;
  };
}

export async function adminStopLiveWatch(token: string, id: string): Promise<LiveWatchSession> {
  const r = await fetch(`${API}/api/admin/live-watch/${encodeURIComponent(id)}/stop`, {
    method: 'POST', headers: { 'X-Admin-Token': resolveAdminToken(token) },
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Stop failed (${r.status})`);
  return data as LiveWatchSession;
}

export async function adminFetchLiveWatchSettings(token: string): Promise<LiveWatchSettings> {
  const r = await fetch(`${API}/api/admin/live-watch/settings`, { headers: { 'X-Admin-Token': resolveAdminToken(token) } });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Settings request failed (${r.status})`);
  return data as LiveWatchSettings;
}

export async function adminUpdateLiveWatchSettings(token: string, patch: Partial<LiveWatchSettings>): Promise<LiveWatchSettings> {
  const r = await fetch(`${API}/api/admin/live-watch/settings`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-Admin-Token': resolveAdminToken(token) },
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Settings update failed (${r.status})`);
  return data as LiveWatchSettings;
}
