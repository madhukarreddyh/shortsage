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
  live_watch: boolean; seats: number | null; is_active: boolean; features: string[];
  /** YouTube auto-post (Phase 2): Creator and above can publish a
   *  rendered clip to their own YouTube account; Free cannot. The
   *  server enforces it — the UI only hides the button. */
  auto_post_enabled: boolean;
  /** Smart reframe (Phase 4): face tracking / two-person / moving
   *  crops need Studio Pro or above. The server is the real gate —
   *  the UI only hides or locks the controls. */
  face_tracking_enabled: boolean;
  /** Stock B-roll (Phase 5): overlaying stock footage inserts
   *  needs Studio Pro or above. The server is the real gate — the
   *  UI only hides or locks the controls. */
  broll_enabled: boolean;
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
  /** Phase 7: the workspace this project lives in, or null for a
   *  personal / legacy project. The server sets it, never the client. */
  workspace_id?: string | null;
  max_clip_sec?: number | null;
  /** Recipes (docs/recipes-spec.md): the applied recipe slug and
   *  the clean-up defaults it sets. Absent on projects that never
   *  had a recipe — the page then uses its usual defaults. */
  recipe?: string | null;
  clean_remove_silence?: boolean | null;
  clean_remove_fillers?: boolean | null;
  clean_strength?: string | null;
  quality?: QualityInfo | null;
};

export function retentionLabel(days: number | null): string {
  return days === null ? 'Permanent' : `${days} days`;
}

/** Expiry countdown, computed from the project's stored expires_at —
 *  the same value the backend sweeper reads (see backend
 *  app/expiry_notice.countdown, which this mirrors). Never recompute
 *  an expiry from the plan or created_at here. Labels match the
 *  backend exactly: "Deletes in N days" /
 *  "Expires in N hours" / "Expires in less than 1 hour".
 *  urgency: "none" | "soon" (in the 2-day warning window) |
 *  "urgent" (under 1 day left) | "expired" | "permanent". */
export type ExpiryCountdown = {
  permanent: boolean; expired: boolean; daysLeft: number | null;
  hoursLeft: number | null; label: string;
  urgency: 'none' | 'soon' | 'urgent' | 'expired' | 'permanent';
};
export function expiryCountdown(expiresAt: string | null, now: Date = new Date()): ExpiryCountdown {
  if (!expiresAt) {
    return { permanent: true, expired: false, daysLeft: null, hoursLeft: null, label: 'Never auto-deletes', urgency: 'permanent' };
  }
  const expiry = new Date(expiresAt);
  if (Number.isNaN(expiry.getTime())) {
    return { permanent: true, expired: false, daysLeft: null, hoursLeft: null, label: 'Never auto-deletes', urgency: 'permanent' };
  }
  const seconds = (expiry.getTime() - now.getTime()) / 1000;
  if (seconds <= 0) {
    return { permanent: false, expired: true, daysLeft: 0, hoursLeft: 0, label: 'Expired', urgency: 'expired' };
  }
  const daysLeft = Math.ceil(seconds / 86400);
  const hoursLeft = Math.ceil(seconds / 3600);
  if (daysLeft >= 2) {
    return { permanent: false, expired: false, daysLeft, hoursLeft, label: `Deletes in ${daysLeft} days`, urgency: seconds <= 2 * 86400 ? 'soon' : 'none' };
  }
  if (seconds < 3600) {
    return { permanent: false, expired: false, daysLeft, hoursLeft, label: 'Expires in less than 1 hour', urgency: 'urgent' };
  }
  if (hoursLeft >= 1) {
    return { permanent: false, expired: false, daysLeft, hoursLeft, label: `Expires in ${hoursLeft} hour${hoursLeft === 1 ? '' : 's'}`, urgency: 'urgent' };
  }
  return { permanent: false, expired: false, daysLeft, hoursLeft, label: 'Expires in less than 1 hour', urgency: 'urgent' };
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
  // 5-second dedupe (self-429 fix): the dashboard mounts two plan
  // readers at once (credits card + upload form) — they share one
  // in-flight request instead of firing two. The window is 5 s, so a
  // later navigation still re-fetches fresh prices.
  const qs = country ? `?country=${encodeURIComponent(country)}` : '';
  return cachedCall(`plans:${country ?? ''}`, DEDUPE_TTL_MS, async () => {
    const r = await fetch(`${API}/api/plans${qs}`, { cache: 'no-store' });
    if (!r.ok) throw new Error(`Plans request failed: ${r.status}`);
    return r.json() as Promise<Plan[]>;
  });
}

/** A one-off processing-minutes pack (top-up). Prices are minor
 *  units, from the server store — never hardcoded. */

/** The automated weekly home-page showcase (GET /api/showcase/week):
 *  this week's clips, picked automatically by virality score, plus
 *  the creators behind the featured user clips. */
export type ShowcaseClip = {
  id: string; title: string; score: number | null; duration: string;
  duration_sec: number; range: string; emotion: string; caption: string;
  source: 'stock' | 'user'; thumbnail_url: string; video_url: string;
};

export type ShowcaseCreator = {
  name: string; photo_url: string | null; subscribers: number | null;
  platform: string | null;
};

export type ShowcaseWeek = {
  week_key: string; week_start: string;
  clips: ShowcaseClip[]; creators: ShowcaseCreator[];
};

export type AdminShowcase = {
  current: ShowcaseWeek;
  history: { week_key: string; clip_ids: string[]; clips: { id: string; title: string }[] }[];
};

export async function fetchShowcaseWeek(): Promise<ShowcaseWeek | null> {
  // Public, no auth. Null on ANY failure — the caller falls back to
  // the static stock set, so the landing page never breaks when the
  // API is unreachable.
  try {
    const r = await fetch(`${API}/api/showcase/week`, { cache: 'no-store' });
    if (!r.ok) return null;
    return (await r.json()) as ShowcaseWeek;
  } catch {
    return null;
  }
}

export async function fetchAdminShowcase(): Promise<AdminShowcase> {
  const r = await fetch(`${API}/api/admin/showcase`, { credentials: 'include', cache: 'no-store' });
  if (!r.ok) throw new Error(`Showcase request failed: ${r.status}`);
  return r.json() as Promise<AdminShowcase>;
}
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

/** Public support contact: the support email from the admin setting
 *  (backend/data/admin_settings.json, "support" section), served by
 *  GET /api/support/contact — never hardcoded. The policy pages
 *  (Terms, Privacy, FAQ) render it from here. Returns null when the
 *  backend cannot be reached or returns no usable address, so pages
 *  fall back to the contact page link instead of showing nothing. */
export async function fetchSupportEmail(): Promise<string | null> {
  try {
    const r = await fetch(`${API}/api/support/contact`, { cache: 'no-store' });
    if (!r.ok) return null;
    const data = (await r.json()) as { support_email?: unknown };
    const email = typeof data.support_email === 'string' ? data.support_email.trim() : '';
    return email.includes('@') ? email : null;
  } catch {
    return null;
  }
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

/** Support tickets + Business contact (dashboard Support page and
 *  /handrika/support). Tickets carry a category, a message thread
 *  and image/video attachments; attachments are deleted from the
 *  server automatically when the ticket is solved. */

export type SupportCategory = 'billing' | 'video_problem' | 'account' | 'other';

export const SUPPORT_CATEGORIES: { value: SupportCategory; label: string }[] = [
  { value: 'billing', label: 'Billing' },
  { value: 'video_problem', label: 'Video problem' },
  { value: 'account', label: 'Account' },
  { value: 'other', label: 'Other' },
];

export type SupportTicketAttachment = {
  id: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  kind: 'image' | 'video';
  uploaded_by: string;
  created_at: number;
  deleted: boolean;
};

export type SupportTicketMessage = {
  id: string;
  author: 'user' | 'admin';
  message: string;
  created_at: number;
  attachments: SupportTicketAttachment[];
};

export type SupportTicketStatus = 'open' | 'in_progress' | 'resolved' | 'closed';

export type SupportTicket = {
  id: string;
  user_email: string;
  category: SupportCategory;
  subject: string;
  status: SupportTicketStatus;
  messages: SupportTicketMessage[];
  created_at: number;
  updated_at: number;
  resolved_at: number | null;
  attachments_deleted: boolean;
  attachments_deleted_at: number | null;
};

export type BusinessContactRequest = {
  id: string;
  user_email: string;
  name: string;
  company: string;
  team_size: number;
  contact_email: string;
  message: string;
  plan_slug: string;
  status: 'new' | 'replied';
  created_at: number;
  replied_at: number | null;
};

export type SupportSettings = {
  max_image_bytes: number;
  max_video_bytes: number;
  max_files_per_upload: number;
  max_files_per_ticket: number;
};

/** POST a FormData body with the user's auth headers (the JSON
 *  helper above forces a JSON content type, which would break
 *  multipart uploads). Same 401-refresh dance as
 *  authenticatedFetch, minus the JSON body handling. */
export async function authedFormData(path: string, form: FormData): Promise<unknown> {
  const { authHeaders, refreshSession, clearSession } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const headers: Record<string, string> = { ...deviceHeaders(), ...authHeaders() };
  let r = await fetch(`${API}${path}`, { method: 'POST', body: form, headers, cache: 'no-store' });
  if (r.status === 401) {
    const refreshed = await refreshSession();
    if (refreshed) {
      r = await fetch(`${API}${path}`, { method: 'POST', body: form, headers: { ...headers, ...authHeaders() }, cache: 'no-store' });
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

export async function fetchSupportTickets(): Promise<SupportTicket[]> {
  return (await authenticatedFetch('/api/support/tickets')) as SupportTicket[];
}

export async function fetchSupportTicket(id: string): Promise<SupportTicket> {
  return (await authenticatedFetch(`/api/support/tickets/${id}`)) as SupportTicket;
}

export async function createSupportTicket(form: FormData): Promise<SupportTicket> {
  return (await authedFormData('/api/support/tickets', form)) as SupportTicket;
}

export async function replySupportTicket(id: string, form: FormData): Promise<SupportTicket> {
  return (await authedFormData(`/api/support/tickets/${id}/replies`, form)) as SupportTicket;
}

export async function closeSupportTicket(id: string): Promise<SupportTicket> {
  return (await authenticatedFetch(`/api/support/tickets/${id}/close`, { method: 'POST' })) as SupportTicket;
}

export async function fetchMyBusinessContacts(): Promise<BusinessContactRequest[]> {
  return (await authenticatedFetch('/api/support/business-contact')) as BusinessContactRequest[];
}

export async function submitBusinessContact(body: {
  name: string;
  company: string;
  team_size: number;
  contact_email: string;
  message: string;
}): Promise<BusinessContactRequest> {
  return (await authenticatedFetch('/api/support/business-contact', {
    method: 'POST',
    body: JSON.stringify(body),
  })) as BusinessContactRequest;
}

/** Download a ticket attachment in the browser: the endpoint needs
 *  the Bearer token, so a plain link would 401 — fetch as a blob
 *  with auth headers and trigger the download from an object URL. */
export async function downloadSupportAttachment(ticketId: string, attachmentId: string, filename: string): Promise<void> {
  const { authHeaders } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const r = await fetch(`${API}/api/support/tickets/${ticketId}/attachments/${attachmentId}`, {
    headers: { ...deviceHeaders(), ...authHeaders() },
    cache: 'no-store',
  });
  if (!r.ok) throw new Error(`Download failed: ${r.status}`);
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

export async function adminFetchSupportTickets(status?: string): Promise<SupportTicket[]> {
  const q = status ? `?status=${encodeURIComponent(status)}` : '';
  const r = await fetch(`${API}/api/admin/support/tickets${q}`, { credentials: 'include', cache: 'no-store' });
  if (!r.ok) throw new Error(`Support tickets request failed: ${r.status}`);
  return r.json() as Promise<SupportTicket[]>;
}

export async function adminFetchSupportTicket(id: string): Promise<SupportTicket> {
  const r = await fetch(`${API}/api/admin/support/tickets/${id}`, { credentials: 'include', cache: 'no-store' });
  if (!r.ok) throw new Error(`Support ticket request failed: ${r.status}`);
  return r.json() as Promise<SupportTicket>;
}

export async function adminReplySupportTicket(id: string, form: FormData): Promise<SupportTicket> {
  const r = await fetch(`${API}/api/admin/support/tickets/${id}/replies`, { method: 'POST', body: form, credentials: 'include' });
  if (!r.ok) {
    const detail = (await r.json().catch(() => null)) as { detail?: string } | null;
    throw new Error(detail?.detail ?? `Reply failed: ${r.status}`);
  }
  return r.json() as Promise<SupportTicket>;
}

export async function adminUpdateSupportTicketStatus(id: string, status: SupportTicketStatus): Promise<SupportTicket> {
  const r = await fetch(`${API}/api/admin/support/tickets/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify({ status }),
  });
  if (!r.ok) {
    const detail = (await r.json().catch(() => null)) as { detail?: string } | null;
    throw new Error(detail?.detail ?? `Status update failed: ${r.status}`);
  }
  return r.json() as Promise<SupportTicket>;
}

export async function adminDownloadSupportAttachment(ticketId: string, attachmentId: string, filename: string): Promise<void> {
  const r = await fetch(`${API}/api/admin/support/tickets/${ticketId}/attachments/${attachmentId}`, { credentials: 'include', cache: 'no-store' });
  if (!r.ok) throw new Error(`Download failed: ${r.status}`);
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

export async function adminFetchBusinessContacts(status?: string): Promise<BusinessContactRequest[]> {
  const q = status ? `?status=${encodeURIComponent(status)}` : '';
  const r = await fetch(`${API}/api/admin/support/business-contacts${q}`, { credentials: 'include', cache: 'no-store' });
  if (!r.ok) throw new Error(`Business contacts request failed: ${r.status}`);
  return r.json() as Promise<BusinessContactRequest[]>;
}

export async function adminMarkBusinessContactReplied(id: string): Promise<BusinessContactRequest> {
  const r = await fetch(`${API}/api/admin/support/business-contacts/${id}`, { method: 'PATCH', credentials: 'include' });
  if (!r.ok) throw new Error(`Mark replied failed: ${r.status}`);
  return r.json() as Promise<BusinessContactRequest>;
}

export async function adminGetSupportSettings(): Promise<SupportSettings> {
  const r = await fetch(`${API}/api/admin/support/settings`, { credentials: 'include', cache: 'no-store' });
  if (!r.ok) throw new Error(`Support settings request failed: ${r.status}`);
  return r.json() as Promise<SupportSettings>;
}

export async function adminUpdateSupportSettings(patch: Partial<SupportSettings>): Promise<SupportSettings> {
  const r = await fetch(`${API}/api/admin/support/settings`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(patch),
  });
  if (!r.ok) {
    const detail = (await r.json().catch(() => null)) as { detail?: string } | null;
    throw new Error(detail?.detail ?? `Settings update failed: ${r.status}`);
  }
  return r.json() as Promise<SupportSettings>;
}

/** Bug bounty / responsible disclosure. The public report form needs
 *  no login — the server validates and rate-limits it (5/hour per
 *  IP). Reporters can never read reports back: there is no public
 *  read endpoint at all, only the hall of fame (names the admin
 *  publicly thanked, with consent) and the submit response
 *  (report id only). No reward is promised anywhere. */
export type SecuritySeverity = 'critical' | 'high' | 'medium' | 'low';
export type SecurityStatus = 'new' | 'triaging' | 'confirmed' | 'fixed' | 'rewarded' | 'declined';

export type SecurityReportCreateBody = {
  title: string;
  description: string;
  steps: string;
  severity: SecuritySeverity;
  contact_email: string;
  reporter_name?: string;
  hall_of_fame_consent?: boolean;
};

export type SecurityReport = {
  id: string;
  title: string;
  description: string;
  steps: string;
  severity: SecuritySeverity;
  contact_email: string;
  reporter_name: string | null;
  hall_of_fame_consent: boolean;
  status: SecurityStatus;
  admin_notes: string;
  reward_type: 'money' | 'minutes' | 'thanks' | null;
  reward_amount: number | null;
  reward_minutes: number | null;
  created_at: number;
  updated_at: number;
};

export type HallOfFameEntry = { name: string; severity: string; status: string };

export async function submitSecurityReport(body: SecurityReportCreateBody): Promise<{ id: string; status: string; detail: string }> {
  const r = await fetch(`${API}/api/security/reports`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const detail = (await r.json().catch(() => null)) as { detail?: string } | null;
    throw new Error(detail?.detail ?? `Security report failed: ${r.status}`);
  }
  return r.json() as Promise<{ id: string; status: string; detail: string }>;
}

export async function fetchSecurityHallOfFame(): Promise<HallOfFameEntry[]> {
  const r = await fetch(`${API}/api/security/hall-of-fame`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Hall of fame request failed: ${r.status}`);
  const data = (await r.json()) as { hall_of_fame: HallOfFameEntry[] };
  return data.hall_of_fame;
}

export async function adminFetchSecurityReports(status?: string, severity?: string): Promise<SecurityReport[]> {
  const q = new URLSearchParams();
  if (status) q.set('status', status);
  if (severity) q.set('severity', severity);
  const suffix = q.toString() ? `?${q.toString()}` : '';
  const r = await fetch(`${API}/api/admin/security-reports${suffix}`, { credentials: 'include', cache: 'no-store' });
  if (!r.ok) throw new Error(`Security reports request failed: ${r.status}`);
  return r.json() as Promise<SecurityReport[]>;
}

export async function adminUpdateSecurityReport(id: string, patch: Partial<Pick<SecurityReport, 'status' | 'admin_notes' | 'reward_type' | 'reward_amount' | 'reward_minutes'>>): Promise<SecurityReport> {
  const r = await fetch(`${API}/api/admin/security-reports/${id}`, {
    method: 'PATCH',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!r.ok) {
    const detail = (await r.json().catch(() => null)) as { detail?: string } | null;
    throw new Error(detail?.detail ?? `Security report update failed: ${r.status}`);
  }
  return r.json() as Promise<SecurityReport>;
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
   *  first_yearly_percent_off and flash_sale. */
  months_free?: number | null;
  percent?: number | null;
  /** Flash sales only: the plan slugs covered (empty = all
   *  fixed-price paid plans), the billing periods covered
   *  ("monthly" | "yearly" | "both") and the live window. */
  plan_slugs?: string[];
  billing?: string;
  starts_at?: string | null;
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
  plan_slugs?: string[];
  billing?: string;
  starts_at?: string | null;
  ends_at: string | null;
};

/** A live flash sale, with the server-computed sale prices. The
 *  price a visitor sees is always a sale_minor from this payload —
 *  the page never discounts a price itself. server_now is the
 *  server clock the countdown ticks from. */
export type FlashSalePrice = {
  plan_slug: string;
  billing: string;
  currency: string;
  percent: number;
  /** The per-month figure the card shows big (yearly: the
   *  per-month equivalent, not the total). */
  base_minor: number;
  base_major: number;
  /** Yearly only: the full-year total the card shows small. */
  base_total_minor: number | null;
  sale_minor: number;
  sale_major: number;
  sale_total_minor: number | null;
};

export type FlashSale = {
  active: boolean;
  sale: PublicOffer | null;
  server_now: string;
  prices: FlashSalePrice[];
};

export async function fetchFlashSale(): Promise<FlashSale> {
  const r = await fetch(`${API}/api/flash-sale`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Flash sale request failed: ${r.status}`);
  return r.json() as Promise<FlashSale>;
}

/** Live admin activity — jobs running right now, and range stats.
 *  Every number is computed server-side from stored data. */
export type ActivityJob = {
  id: string;
  kind: string;
  video_name: string | null;
  user_email: string | null;
  project_id: string | null;
  project_title: string | null;
  status: string;
  stage: string;
  stage_label: string;
  percent: number;
  elapsed_seconds: number;
  queue_state: 'running' | 'queued' | 'waiting' | 'stale';
  queue_position: number | null;
  pro_wait: { reason: string; since: number | null } | null;
  updated_at: number | null;
};

export type ActivityLive = {
  queue: { backend: string | null; pending_count: number; active_count: number; max_heavy_jobs: number | null; job_timeout_sec: number | null };
  running_count: number;
  queued_count: number;
  waiting_count: number;
  stale_count: number;
  jobs: ActivityJob[];
  stale_jobs: ActivityJob[];
};

export type ActivityStats = {
  range: string;
  label: string;
  start: string;
  end: string;
  users: { total: number; free: number; paid: number; signups_in_range: number };
  conversions: { count: number; rate_percent: number | null; events: { email: string; converted_at: string; from_plan: string; to_plan: string }[] };
  usage: { minutes_used: number; videos_analysed: number; renders: number; render_seconds: number };
  revenue: { plans: Record<string, number>; offers: Record<string, number>; offers_by_id: Record<string, number>; topups: Record<string, number>; total: Record<string, number> };
  storage: { now: { total_bytes: number; users: number; projects: number }; snapshots: { date: string; total_bytes: number; users: number; projects: number }[]; note: string | null };
  errors: string[];
};

export async function fetchAdminActivityLive(): Promise<ActivityLive> {
  const r = await fetch(`${API}/api/admin/activity/live`, { credentials: 'include' });
  if (!r.ok) throw new Error(`Activity request failed: ${r.status}`);
  return r.json() as Promise<ActivityLive>;
}

export async function fetchAdminActivityStats(range: string): Promise<ActivityStats> {
  const r = await fetch(`${API}/api/admin/activity/stats?range=${encodeURIComponent(range)}`, { credentials: 'include' });
  if (!r.ok) throw new Error(`Activity stats request failed: ${r.status}`);
  return r.json() as Promise<ActivityStats>;
}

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

export async function adminUpdateOffer(id: string, patch: Partial<Pick<Offer, 'name' | 'description' | 'enabled' | 'ends_at' | 'months_free' | 'percent' | 'plan_slugs' | 'billing' | 'starts_at'>>): Promise<Offer> {
  const r = await fetch(`${API}/api/admin/offers/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(patch),
  });
  if (!r.ok) throw new Error(`Offer update failed: ${r.status}`);
  return r.json() as Promise<Offer>;
}

export async function adminCreateOffer(body: { id: string; name: string; description?: string; kind?: string; months_free?: number | null; percent?: number | null; enabled?: boolean; ends_at?: string | null; plan_slugs?: string[]; billing?: string; starts_at?: string | null }): Promise<Offer> {
  const r = await fetch(`${API}/api/admin/offers`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`Offer create failed: ${r.status}`);
  return r.json() as Promise<Offer>;
}

/** The object-shaped login error detail from the anti-cheat
 *  redesign (2026-11-27): a wrong password / unknown email answers
 *  400 with this object instead of a plain string, so the login
 *  form can tell a human-check from a lock. */
export type LoginErrorDetail = {
  message: string;
  human_check_required: boolean;
  locked: boolean;
  retry_after_seconds: number | null;
};

export type AuthResult = {
  ok: boolean; detail: string; status: number; retry_after: number | null; data: unknown;
  /** The raw `detail` from the error response when it is an
   *  object (the login 400 above) — null for plain-string details.
   *  Callers read human_check_required / locked / retry_after_seconds
   *  from here; `detail` always carries the plain message. */
  detailObj?: LoginErrorDetail | null;
};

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

/** Transient failures worth one more try: the server waking up
 *  (502/503/504) or the connection dropping mid-request. A 4xx is
 *  never retried — the server answered, and the answer stands. */
const TRANSIENT_RETRY_STATUSES = new Set([502, 503, 504]);
/** Backoff between retries: ~1s, then ~2s (2 retries max). */
const TRANSIENT_RETRY_DELAYS_MS = [1000, 2000];

/** Whether a call may be auto-retried on a transient failure.
 *  Payment and billing calls are NEVER auto-retried: a POST that
 *  creates an order, a subscription, or a top-up must not run twice
 *  because its first answer was lost on a dropped connection — the
 *  user retries those by hand, and the order/subscribe calls
 *  already reuse the same order when they do. Reads (GET/HEAD) to
 *  those paths are safe to retry. */
function isTransientRetryable(path: string, init: RequestInit): boolean {
  const method = (init.method ?? 'GET').toUpperCase();
  if (method === 'GET' || method === 'HEAD') return true;
  return !(path.startsWith('/api/billing/') || path.startsWith('/api/payments/'));
}

/** Authenticated fetch. Sends the Supabase access token (when a
 *  session exists) + the device id on every call. On a 401 it tries
 *  ONE token refresh and retries; if that fails too, the session is
 *  cleared and an ApiError(401) is thrown — the calling page then
 *  redirects to /login. Public pages never call this, so a 401 here
 *  always means "sign in again".
 *
 *  On a MOMENTARY failure — the connection dropping (fetch throws a
 *  TypeError) or the server waking up (502/503/504) — it retries
 *  twice (~1s, then ~2s) before failing with the honest error, so
 *  a phone on a flaky mobile network does not fail on one dropped
 *  packet. A 4xx is never retried, and neither is a payment or
 *  billing POST (see isTransientRetryable). */
export async function authenticatedFetch(path: string, init: RequestInit = {}): Promise<unknown> {
  const { authHeaders, refreshSession, clearSession } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const retryable = isTransientRetryable(path, init);
  for (let attempt = 0; ; attempt++) {
    const headers: Record<string, string> = {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...deviceHeaders(),
      ...authHeaders(),
      ...((init.headers as Record<string, string> | undefined) ?? {}),
    };
    let r: Response;
    try {
      r = await fetch(`${API}${path}`, { ...init, headers, cache: 'no-store' });
    } catch (e) {
      // The connection dropped before the server could answer.
      if (retryable && e instanceof TypeError && attempt < TRANSIENT_RETRY_DELAYS_MS.length) {
        await sleep(TRANSIENT_RETRY_DELAYS_MS[attempt]);
        continue;
      }
      throw e;
    }
    if (r.status === 401) {
      const refreshed = await refreshSession();
      if (refreshed) {
        const retryHeaders: Record<string, string> = { ...headers, ...authHeaders() };
        try {
          r = await fetch(`${API}${path}`, { ...init, headers: retryHeaders, cache: 'no-store' });
        } catch (e) {
          if (retryable && e instanceof TypeError && attempt < TRANSIENT_RETRY_DELAYS_MS.length) {
            await sleep(TRANSIENT_RETRY_DELAYS_MS[attempt]);
            continue;
          }
          throw e;
        }
      }
    }
    // The server is waking up or briefly overloaded — a momentary
    // 502/503/504, not a real answer.
    if (retryable && TRANSIENT_RETRY_STATUSES.has(r.status)
        && attempt < TRANSIENT_RETRY_DELAYS_MS.length) {
      await sleep(TRANSIENT_RETRY_DELAYS_MS[attempt]);
      continue;
    }
    const data = await r.json().catch(() => ({}));
    if (r.status === 401) {
      clearSession();
      throw new ApiError(401, errorDetail(data, 'Your session expired. Sign in again.'), (data as { detail?: unknown }).detail);
    }
    if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Request failed (${r.status})`), (data as { detail?: unknown }).detail);
    return data;
  }
}

/** Session promise cache for read-only lookups (rate-limit self-429
 *  fix, 2026-11-26): the app was firing the same reads on every page
 *  mount — flags, recipes, transcription quality, caption style,
 *  media-library catalogue, admin identity — and each one cost a
 *  request against the per-user general limit (Free: 60/min), so a
 *  project page that fires ~40 calls in 30s tripped its own limit
 *  and half-loaded. Two windows:
 *  - STABLE_TTL_MS (5 min): admin-managed lookups that change
 *    rarely. The server still enforces every flag/gate on each
 *    action, so a stale copy only hides or shows a button for up to
 *    5 minutes after an admin change — never a permission.
 *  - DEDUPE_TTL_MS (5 s): same-tick fan-out — several components
 *    mounting at once (usage, plans) must share one in-flight
 *    request instead of firing 2–3 identical ones. 5 s is short
 *    enough that a refresh after an action (upload, delete) still
 *    re-fetches; it only collapses the mount burst.
 *  A rejected fetch never poisons the cache: the entry is dropped so
 *  the next caller retries for real. */
const STABLE_TTL_MS = 5 * 60 * 1000;
const DEDUPE_TTL_MS = 5 * 1000;
type CacheEntry = { at: number; promise: Promise<unknown> };
const readCache = new Map<string, CacheEntry>();

function cachedCall<T>(key: string, ttlMs: number, fn: () => Promise<T>): Promise<T> {
  const hit = readCache.get(key);
  if (hit && Date.now() - hit.at < ttlMs) return hit.promise as Promise<T>;
  const p = fn();
  readCache.set(key, { at: Date.now(), promise: p });
  p.catch(() => { if (readCache.get(key)?.promise === p) readCache.delete(key); });
  return p;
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
  // Login failures carry an OBJECT detail ({message,
  // human_check_required, locked, retry_after_seconds}) — keep it
  // whole in detailObj and put only its message in `detail`, so
  // callers never see "[object Object]".
  const rawDetail = (data as { detail?: unknown }).detail;
  const detailObj = (rawDetail && typeof rawDetail === 'object' && !Array.isArray(rawDetail)
    ? (rawDetail as LoginErrorDetail) : null);
  const detailText = detailObj && typeof detailObj.message === 'string' && detailObj.message
    ? detailObj.message
    : String((data as { detail?: unknown }).detail ?? (data as { message?: unknown }).message ?? `Request failed (${r.status})`);
  return {
    ok: r.ok,
    detail: detailText,
    status: r.status,
    retry_after: Number.isFinite(retryAfter) ? retryAfter : null,
    detailObj,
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

export async function adminLogin(email: string, password: string, totpCode?: string): Promise<{ email: string; expires_in: number }> {
  const r = await fetch(`${API}/api/admin/login`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    // Optional admin 2FA (TOTP, default off): the code rides along
    // only when the admin typed one. When 2FA is on and the code is
    // missing or wrong the server answers 401 with "Invalid or
    // missing two-factor code." — shown verbatim by the login page.
    body: JSON.stringify({ email, password, ...(totpCode ? { totp_code: totpCode } : {}) }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin login failed (${r.status})`));
  return data as { email: string; expires_in: number };
}

export async function adminMe(): Promise<{ email: string | null; via: string }> {
  // 5-minute cache (self-429 fix): AdminShell calls this on every
  // admin page mount, and navigating between admin pages re-mounts
  // it each time — without the cache the /api/admin/me calls alone
  // could eat the 30/min admin budget and stick the shell on
  // "Checking admin sign-in...". The server still enforces admin on
  // every admin endpoint, so a cached identity never grants access.
  return cachedCall('admin-me', STABLE_TTL_MS, async () => {
    const r = await fetch(`${API}/api/admin/me`, { credentials: 'include' });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Admin check failed (${r.status})`));
    return data as { email: string | null; via: string };
  });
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

// --- Phone verification (SMS OTP) ---------------------------------------
// Gated by the `phone_verification` feature flag (GET /api/flags,
// default OFF). When the flag is off the signup page never shows a
// phone step and these endpoints answer 503/422 with a plain
// message — which is passed through here verbatim, never rewritten.
// The OTP is NEVER returned by the server. A 429 carries a
// Retry-After header and is surfaced as a friendly "try again in…"
// message via rateLimitMessage.
export async function sendPhoneOtp(phone: string): Promise<{ detail: string }> {
  const r = await fetch(`${API}/api/auth/phone/send-otp`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ phone }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    if (r.status === 429) {
      const raw = r.headers.get('Retry-After');
      const secs = raw == null ? null : Number.parseInt(raw, 10);
      throw new Error(rateLimitMessage(Number.isFinite(secs) ? secs : null));
    }
    throw new Error(String((data as { detail?: string }).detail ?? `Could not send the code (${r.status}).`));
  }
  return data as { detail: string };
}

export async function verifyPhoneOtp(phone: string, otp: string): Promise<{ verified: boolean }> {
  const r = await fetch(`${API}/api/auth/phone/verify-otp`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ phone, otp }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    if (r.status === 429) {
      const raw = r.headers.get('Retry-After');
      const secs = raw == null ? null : Number.parseInt(raw, 10);
      throw new Error(rateLimitMessage(Number.isFinite(secs) ? secs : null));
    }
    throw new Error(String((data as { detail?: string }).detail ?? `Could not verify the code (${r.status}).`));
  }
  return data as { verified: boolean };
}

// --- Admin: phone verification (SMS provider) settings -------------------
// The server NEVER returns stored credentials — only `configured`
// plus masked hints (e.g. a truncated SID / sender id). Credential
// fields are write-only: the admin types a new value to set it, and
// leaving a field blank keeps the stored value. The test-send button
// sends a real SMS to the entered number, so it only ever fires on
// an explicit admin click.
export type PhoneVerificationProvider = 'twilio' | 'msg91' | 'mock';

export type PhoneVerificationSettings = {
  provider: PhoneVerificationProvider;
  configured: boolean;
  /** Masked hints only — never a credential value. */
  twilio_sid_hint?: string | null;
  twilio_from_hint?: string | null;
  msg91_sender_hint?: string | null;
};

export type PhoneVerificationSettingsPatch = {
  provider?: PhoneVerificationProvider;
  twilio_sid?: string;
  twilio_token?: string;
  twilio_from?: string;
  msg91_auth_key?: string;
  msg91_sender?: string;
};

export async function adminGetPhoneVerificationSettings(): Promise<PhoneVerificationSettings> {
  const r = await fetch(`${API}/api/admin/phone-verification/settings`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Phone verification settings request failed (${r.status})`));
  return data as PhoneVerificationSettings;
}

export async function adminUpdatePhoneVerificationSettings(patch: PhoneVerificationSettingsPatch): Promise<PhoneVerificationSettings> {
  const r = await fetch(`${API}/api/admin/phone-verification/settings`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Phone verification settings update failed (${r.status})`));
  return data as PhoneVerificationSettings;
}

export async function adminTestPhoneSend(phone: string): Promise<{ detail: string }> {
  const r = await fetch(`${API}/api/admin/phone-verification/test-send`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ phone }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Test SMS failed (${r.status})`));
  return data as { detail: string };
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

// --- Backups + R2 (durable system, W5) ---
// R2 credential VALUES are never returned by any of these endpoints —
// only which of the four are set and where from (env / stored file).
export type R2Settings = {
  values: { R2_ACCOUNT_ID: boolean; R2_ACCESS_KEY_ID: boolean; R2_SECRET_ACCESS_KEY: boolean; R2_BUCKET: boolean };
  sources: { R2_ACCOUNT_ID: string; R2_ACCESS_KEY_ID: string; R2_SECRET_ACCESS_KEY: string; R2_BUCKET: string };
  configured: boolean; endpoint: string | null; bucket: string | null;
};

export type BackupRow = {
  id?: number; name: string; kind: string; location: string;
  size_bytes: number | null; sha256: string | null; status: string;
  created_at: string; verified_at: string | null;
};

export type BackupSettings = {
  enabled: boolean; day_of_week: number; hour: number; minute: number;
  timezone: string; keep_last: number; schedule: string; next_run_at: string;
};

export type BackupHistory = {
  backups: BackupRow[]; history_source: string; db_error: { code: string; message: string } | null;
  settings: BackupSettings; schedule: string; next_run_at: string;
  storage: { backend: string; r2_configured: boolean; r2_reachable: boolean | null; note: string };
  runs: { created_at: string; name: string; kind: string; status: string; errors: string[] }[];
  coverage: { db_tables: string[]; json_stores: string; uploads: string };
};

export async function adminFetchBackups(): Promise<BackupHistory> {
  const r = await fetch(`${API}/api/admin/backups`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load backups (${r.status})`));
  return data as BackupHistory;
}

export async function adminRunBackup(): Promise<unknown> {
  const r = await fetch(`${API}/api/admin/backups/run`, {
    method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: '{}',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Backup failed (${r.status})`));
  return data;
}

export async function adminUpdateBackupSettings(patch: Partial<BackupSettings>): Promise<BackupSettings> {
  const r = await fetch(`${API}/api/admin/backups/settings`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save backup settings (${r.status})`));
  return data as BackupSettings;
}

export async function adminVerifyBackup(name: string): Promise<unknown> {
  const r = await fetch(`${API}/api/admin/backups/${encodeURIComponent(name)}/verify`, {
    method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: '{}',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Verification failed (${r.status})`));
  return data;
}

export async function adminRestoreBackup(name: string): Promise<unknown> {
  const r = await fetch(`${API}/api/admin/backups/${encodeURIComponent(name)}/restore`, {
    method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirm: true }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Restore failed (${r.status})`));
  return data;
}

export async function adminFetchR2(): Promise<R2Settings & { storage: { backend: string; r2_configured: boolean; r2_reachable: boolean | null; r2_error: string | null; note: string } }> {
  const r = await fetch(`${API}/api/admin/storage/r2`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load R2 settings (${r.status})`));
  return data as R2Settings & { storage: { backend: string; r2_configured: boolean; r2_reachable: boolean | null; r2_error: string | null; note: string } };
}

export async function adminUpdateR2(body: {
  R2_ACCOUNT_ID?: string; R2_ACCESS_KEY_ID?: string; R2_SECRET_ACCESS_KEY?: string; R2_BUCKET?: string;
}): Promise<R2Settings> {
  const r = await fetch(`${API}/api/admin/storage/r2`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save R2 settings (${r.status})`));
  return data as R2Settings;
}

export async function adminClearR2(): Promise<R2Settings> {
  const r = await fetch(`${API}/api/admin/storage/r2`, { method: 'DELETE', credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not clear R2 settings (${r.status})`));
  return data as R2Settings;
}

export async function adminTestR2(): Promise<{ reachable: boolean; bucket: string | null; error: string | null }> {
  const r = await fetch(`${API}/api/admin/storage/r2/test`, {
    method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: '{}',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `R2 test failed (${r.status})`));
  return data as { reachable: boolean; bucket: string | null; error: string | null };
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

/** One-call project-page load (rate-limit self-429 fix, 2026-11-26):
 *  GET /api/projects/{id}/bootstrap returns everything the page
 *  fetched in ~11 separate requests on mount — project + plan,
 *  ratio, analysis, Pro-wait state, clips, combined videos, flags,
 *  recipes, transcription-quality picker state and caption-style
 *  defaults — so one page load costs ONE request against the
 *  per-user general limit instead of ~11. Optional pieces degrade
 *  to null/[] exactly as the old per-call try/catch blocks did. */
export type ProjectBootstrap = {
  project: Project;
  plan: Plan | null;
  ratio: ClipRatio;
  analysis: ProjectAnalysis | null;
  pro_wait: ProWaitState | null;
  clips: RenderedClip[];
  combined: CombinedVideo[];
  flags: FeatureFlags;
  recipes: Recipe[];
  transcription_quality: TranscriptionQualityState;
  caption_style: CaptionStyle & { word_captions_enabled: boolean; virality_enabled: boolean };
};

export async function fetchProjectBootstrap(id: string): Promise<ProjectBootstrap> {
  return (await authenticatedFetch(`/api/projects/${id}/bootstrap`)) as ProjectBootstrap;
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
export type HighlightClip = { start: number; end: number; title: string; reason?: string; score?: number | null; score_reason?: string; virality_score?: number | null; hook_score?: number | null; context_score?: number | null; engagement_score?: number | null; emotion?: string | null; emotion_reason?: string; clamped?: boolean };
export type ProjectAnalysis = {
  language: string;
  language_probability: number;
  model: string;
  segments: AnalysisSegment[];
  text: string;
  highlights: HighlightClip[];
  selected: HighlightClip[];
  ai_status: 'configured' | 'not_configured' | 'fallback' | 'language_choice_needed';
  ai_error?: string | null;
  max_clips: number;
  max_clip_sec?: number;
  recommended_max_clip_sec?: number;
  quality?: QualityInfo | null;
  recommended_reason?: string;
  // Language-confidence guard (benchmark3): when true the detected
  // language was below the threshold and no highlights were made —
  // pick the language and re-analyse with it.
  needs_language_choice?: boolean;
  language_confidence_threshold?: number;
  language_forced?: boolean;
  // Set when a forced language could not be forced on the engine
  // used and the language was detected from the audio instead —
  // shown next to the Language line so the user sees why.
  language_note?: string | null;
  // Pro wait: true when this script was made by a Lite-now run
  // (the user chose Lite while Pro was unavailable) — the page
  // shows the accuracy note under the script.
  lite_accuracy_notice?: boolean;
};

export type TranscriptionQuality = 'standard' | 'pro';

export type TranscriptionQualityState = {
  plan_slug: string;
  default_quality: TranscriptionQuality;
  pro_locked: boolean;
  taste_used: boolean;
  names: { standard: string; pro: string };
};

/** Picker state for the signed-in user, resolved server-side:
 *  the default quality, whether Pro is locked (free account whose
 *  one Pro trial video is spent), and the plan. */
export async function fetchTranscriptionQuality(): Promise<TranscriptionQualityState> {
  // 5-minute cache (self-429 fix): admin-managed picker state that
  // changes rarely (an admin rename shows within 5 minutes).
  return cachedCall('transcription-quality', STABLE_TTL_MS, async () => {
    return (await authenticatedFetch('/api/transcription-quality')) as TranscriptionQualityState;
  });
}

/** All 100 languages transcription can be forced to, from the
 *  server (GET /api/transcription/languages). `font_status` is the
 *  caption font status for that language (native / script /
 *  unsupported) from the same resolver the render uses, so the
 *  picker can say honestly what happens to burned-in captions. */
export type TranscriptionLanguage = {
  code: string; name: string; native_name: string;
  font_status: string; font_family: string; message: string;
};

export async function fetchTranscriptionLanguages(): Promise<TranscriptionLanguage[]> {
  const r = await fetch(`${API}/api/transcription/languages`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Transcription languages request failed (${r.status})`));
  return data as TranscriptionLanguage[];
}

export async function analyzeProject(id: string, language?: string, transcriptionQuality?: TranscriptionQuality): Promise<{ job: JobProgress; queue_position: number; transcription_timeout_sec?: number }> {
  const body: Record<string, string> = {};
  if (language) body.language = language;
  if (transcriptionQuality) body.transcription_quality = transcriptionQuality;
  const init: RequestInit = { method: 'POST' };
  if (Object.keys(body).length > 0) init.body = JSON.stringify(body);
  return (await authenticatedFetch(`/api/projects/${id}/analyze`, init)) as { job: JobProgress; queue_position: number; transcription_timeout_sec?: number };
}

export async function fetchAnalysis(id: string): Promise<ProjectAnalysis> {
  return (await authenticatedFetch(`/api/projects/${id}/analysis`)) as ProjectAnalysis;
}

// Pro wait (paid fallback, user decision 2026-11-26): a Pro job
// paused instead of silently falling back to Lite. The message +
// Lite note are server copy — plain words, never a provider name.
export type ProWaitState = {
  project_id: string;
  job_id: string;
  status: 'waiting' | 'resumed' | 'used_lite' | 'cancelled';
  reason: 'pro_limit' | 'pro_unavailable' | 'pro_error';
  message: string;
  lite_note: string;
  waiting_since: string;
  waited_seconds: number;
  forced_language: string | null;
  resumed_at: string | null;
  lite_notice: boolean;
};

export async function fetchProWait(id: string): Promise<ProWaitState> {
  return (await authenticatedFetch(`/api/projects/${id}/pro-wait`)) as ProWaitState;
}

export async function checkProWaitNow(id: string): Promise<{ available: boolean; reason?: string; throttled?: boolean; wait: ProWaitState | null; job?: JobProgress | null }> {
  return (await authenticatedFetch(`/api/projects/${id}/pro-wait/check`, { method: 'POST' })) as { available: boolean; reason?: string; throttled?: boolean; wait: ProWaitState | null; job?: JobProgress | null };
}

export async function useLiteNow(id: string): Promise<{ wait: ProWaitState; job: JobProgress | null }> {
  return (await authenticatedFetch(`/api/projects/${id}/pro-wait/use-lite`, { method: 'POST' })) as { wait: ProWaitState; job: JobProgress | null };
}

export async function cancelProWait(id: string): Promise<{ wait: ProWaitState; job: JobProgress | null }> {
  return (await authenticatedFetch(`/api/projects/${id}/pro-wait/cancel`, { method: 'POST' })) as { wait: ProWaitState; job: JobProgress | null };
}

export async function updateHighlights(id: string, selected: HighlightClip[]): Promise<{ selected: HighlightClip[]; max_clips: number }> {
  return (await authenticatedFetch(`/api/projects/${id}/highlights`, {
    method: 'PATCH',
    body: JSON.stringify({ selected }),
  })) as { selected: HighlightClip[]; max_clips: number };
}

// Prompt-to-clip: one moment found from plain words. Highlight-
// shaped (start/end/title/reason) so the project page can add it
// to the clip list exactly like any other clip.
export type MomentMatch = {
  start: number; end: number; title: string; reason: string;
  snippet: string; matched_terms: string[]; score: number;
};

export type MomentSearchResult = {
  project_id: string; language: string; prompt: string;
  keywords: string[]; matches: MomentMatch[]; message: string;
  caption_font_status: string; caption_font_note: string;
};

export async function searchMoments(id: string, prompt: string): Promise<MomentSearchResult> {
  return (await authenticatedFetch(`/api/projects/${id}/search-moments`, {
    method: 'POST',
    body: JSON.stringify({ prompt }),
  })) as MomentSearchResult;
}

export async function setClipDuration(id: string, max_clip_sec: number): Promise<{ project_id: string; max_clip_sec: number }> {
  return (await authenticatedFetch(`/api/projects/${id}/clip-duration`, {
    method: 'PATCH',
    body: JSON.stringify({ max_clip_sec }),
  })) as { project_id: string; max_clip_sec: number };
}

// --- Recipes: one-tap presets (docs/recipes-spec.md) ---
export type Recipe = {
  slug: string; name: string; description: string;
  settings: {
    max_clip_sec: number; remove_silence: boolean;
    remove_fillers: boolean; strength: string;
  };
};

export type RecipeApplied = {
  project_id: string; recipe: string; name: string;
  applied: string[]; settings: Recipe['settings']; message: string;
};

export async function fetchRecipes(): Promise<Recipe[]> {
  // 5-minute cache (self-429 fix): the recipe list is code-defined
  // and changes only on deploy.
  return cachedCall('recipes', STABLE_TTL_MS, async () => {
    const res = (await authenticatedFetch('/api/recipes')) as { recipes: Recipe[] };
    return res.recipes ?? [];
  });
}

export async function applyRecipe(id: string, recipe: string): Promise<RecipeApplied> {
  return (await authenticatedFetch(`/api/projects/${id}/recipe`, {
    method: 'POST',
    body: JSON.stringify({ recipe }),
  })) as RecipeApplied;
}

// Caption availability by plan: ALL plans include ALL languages
// (user decision 2026-11-25) — there is no plan-based language
// gate anywhere in the frontend. Kept as a function (same
// signature) so existing callers need no change; the server is
// the only authority and it no longer restricts by plan either.
export function captionAllowedForPlan(_code: string, _planSlug: string): boolean {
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
  emotion?: string | null;
  emotion_reason?: string;
  caption_mode?: string;
  caption_fallback?: string;
  animation?: string;
  caption_font_status?: string;
  caption_font_note?: string;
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
  /** Speech enhancement: true when this clip is an enhanced copy of
   *  another clip (enhancement.original_clip_id); the original is
   *  kept so the user can undo back to it. */
  enhanced?: boolean;
  enhancement?: {
    original_clip_id?: string;
    noise_before_dbfs?: number; noise_after_dbfs?: number;
    loudness_before_lufs?: number; loudness_after_lufs?: number;
    snr_before_db?: number; snr_after_db?: number;
    denoise?: boolean; normalize?: boolean;
  } | null;
  video_url: string;
  srt_url: string;
  thumbnail_url: string;
  created_at: number;
};

export async function renderProject(
  id: string,
  body?: { ratio_id?: string; caption_code?: string; clip_titles?: string[]; animation?: string },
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

// --- Auto-edit: one-click clean-up of a whole video ----------------------
// Same detection as the per-clip clean (FFmpeg silencedetect + the
// stored transcript), but over the full video. The edited version is
// a NEW file; the original is never touched. It never re-transcribes
// and never charges processing minutes.
export type AutoEditPreview = {
  project_id: string; language: string; filler_beta: boolean;
  original_seconds: number; silence_seconds: number; filler_seconds: number;
  removed_seconds: number; cleaned_seconds: number; removed_share: number;
  capped: boolean; skipped_seconds: number; warnings: string[]; strength: string;
  caption_font_status: string; caption_font_note: string; message: string;
};

export type AutoEditRecord = {
  project_id: string; status: 'preview' | 'accepted';
  video_url: string; srt_url: string;
  language: string; filler_beta: boolean;
  original_seconds: number; silence_seconds: number; filler_seconds: number;
  removed_seconds: number; cleaned_seconds: number; removed_share: number;
  capped: boolean; skipped_seconds: number; warnings: string[]; strength: string;
  caption_font_status: string; caption_font_note: string; created_at: number;
};

export async function previewAutoEdit(id: string, body: CleanBody): Promise<AutoEditPreview> {
  const data = await authenticatedFetch(`/api/projects/${id}/auto-edit/preview`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return data as AutoEditPreview;
}

export async function startAutoEdit(
  id: string,
  body: CleanBody,
): Promise<{ job: JobProgress; queue_position: number; auto_edit: AutoEditRecord | null }> {
  const data = await authenticatedFetch(`/api/projects/${id}/auto-edit`, {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return data as { job: JobProgress; queue_position: number; auto_edit: AutoEditRecord | null };
}

export async function fetchAutoEdit(id: string): Promise<{ auto_edit: AutoEditRecord | null }> {
  const data = await authenticatedFetch(`/api/projects/${id}/auto-edit`);
  return data as { auto_edit: AutoEditRecord | null };
}

export async function acceptAutoEdit(id: string): Promise<{ auto_edit: AutoEditRecord }> {
  const data = await authenticatedFetch(`/api/projects/${id}/auto-edit/accept`, { method: 'POST' });
  return data as { auto_edit: AutoEditRecord };
}

export async function discardAutoEdit(id: string): Promise<{ discarded: boolean }> {
  const data = await authenticatedFetch(`/api/projects/${id}/auto-edit/discard`, { method: 'POST' });
  return data as { discarded: boolean };
}

// --- Speech enhancement: clearer speech for clips and whole videos -----
// Measurement-driven (noise floor + loudness, see
// docs/speech-enhancement-spec.md). The enhanced clip is a NEW clip;
// the original is kept so the user can undo. The project-level
// enhanced version is a preview until kept or discarded. It never
// re-transcribes and never charges processing minutes.
export type EnhancePreview = {
  clip_id?: string; project_id: string; language: string;
  duration_seconds: number; noise_dbfs: number; speech_dbfs: number; snr_db: number;
  loudness_lufs: number; true_peak_db: number; loudness_range: number;
  denoise: boolean; normalize: boolean; afftdn_nr: number; afftdn_nf: number | null;
  noise_after_dbfs_estimate: number | null; message: string; warnings: string[];
  nothing_to_do: boolean; caption_font_status?: string; caption_font_note?: string;
};

export type EnhanceRecord = {
  project_id: string; status: 'preview' | 'accepted'; video_url: string;
  language: string; duration_seconds: number;
  noise_dbfs: number; noise_after_dbfs: number; speech_dbfs: number;
  snr_db: number; snr_after_db: number; loudness_lufs: number; loudness_after_lufs: number;
  true_peak_db: number; denoise: boolean; normalize: boolean;
  message: string; warnings: string[]; caption_font_status: string; caption_font_note: string;
  created_at: number;
};

export async function previewClipEnhance(clipId: string): Promise<EnhancePreview> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/enhance/preview`, { method: 'POST' });
  return data as EnhancePreview;
}

export async function enhanceClip(
  clipId: string,
): Promise<{ job: JobProgress; queue_position: number; clip: RenderedClip }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/enhance`, { method: 'POST' });
  return data as { job: JobProgress; queue_position: number; clip: RenderedClip };
}

export async function undoClipEnhance(clipId: string): Promise<{ undone: boolean; original_clip: RenderedClip }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/enhance/undo`, { method: 'POST' });
  return data as { undone: boolean; original_clip: RenderedClip };
}

export async function previewProjectEnhance(id: string): Promise<EnhancePreview> {
  const data = await authenticatedFetch(`/api/projects/${id}/enhance/preview`, { method: 'POST' });
  return data as EnhancePreview;
}

export async function startProjectEnhance(
  id: string,
): Promise<{ job: JobProgress; queue_position: number; enhancement: EnhanceRecord | null }> {
  const data = await authenticatedFetch(`/api/projects/${id}/enhance`, { method: 'POST' });
  return data as { job: JobProgress; queue_position: number; enhancement: EnhanceRecord | null };
}

export async function fetchProjectEnhance(id: string): Promise<{ enhancement: EnhanceRecord | null }> {
  const data = await authenticatedFetch(`/api/projects/${id}/enhance`);
  return data as { enhancement: EnhanceRecord | null };
}

export async function acceptProjectEnhance(id: string): Promise<{ enhancement: EnhanceRecord }> {
  const data = await authenticatedFetch(`/api/projects/${id}/enhance/accept`, { method: 'POST' });
  return data as { enhancement: EnhanceRecord };
}

export async function discardProjectEnhance(id: string): Promise<{ discarded: boolean }> {
  const data = await authenticatedFetch(`/api/projects/${id}/enhance/discard`, { method: 'POST' });
  return data as { discarded: boolean };
}

// --- Media library: free music, sound effects, motion graphics ---------
// Free sources only (Pixabay + ShortSage-made overlays, see
// docs/media-library-spec.md). Adding is non-destructive: applying
// to a clip makes a NEW clip, applying to a project makes a separate
// master file — the original is never touched. A library apply never
// re-transcribes and never charges processing minutes.
export type LibraryItem = {
  id: string; kind: 'music' | 'sfx' | 'motion'; title: string; description: string;
  tags: string[]; duration_sec: number | null;
  preview_url: string | null; download_url: string | null; page_url: string | null;
  author: string; source: string; licence: string; credit: string;
  style?: string | null; position?: 'bottom' | 'top' | 'full' | null;
  entry_id?: string | null; volume?: number | null;
  start_sec?: number | null; motion_type?: string | null;
};

export type LibraryRecord = {
  scope_id: string;
  music: LibraryItem | null;
  sfx: LibraryItem[];
  overlays: LibraryItem[];
  applied_clip_id: string | null;
  status: 'preview' | 'accepted';
  created_at: string | null; updated_at: string | null;
  message?: string;
  video_url?: string; srt_url?: string; has_master?: boolean;
};

export async function fetchMediaLibrary(
  q = '', kind = '', licence = '', live = false,
): Promise<{ items: LibraryItem[] }> {
  const params = new URLSearchParams();
  if (q) params.set('q', q);
  if (kind) params.set('kind', kind);
  if (licence) params.set('licence', licence);
  if (live) params.set('live', 'true');
  const query = params.toString();
  // 5-minute cache per query (self-429 fix): the catalogue is an
  // admin-managed list that changes rarely; the media-library box
  // mounts on every project page and re-browses on each keystroke
  // filter change, so identical queries share one request.
  return cachedCall(`media-library:${query}`, STABLE_TTL_MS, async () => {
    const data = await authenticatedFetch(`/api/media-library${query ? `?${query}` : ''}`);
    return data as { items: LibraryItem[] };
  });
}

export async function fetchMediaLibraryStatus(): Promise<{
  pixabay_configured: boolean; pixabay_licence: string; audio_note: string; motion_note: string;
}> {
  // 5-minute cache (self-429 fix): provider configuration changes
  // only when an admin saves a key.
  return cachedCall('media-library-status', STABLE_TTL_MS, async () => {
    const data = await authenticatedFetch('/api/media-library/provider-status');
    return data as {
      pixabay_configured: boolean; pixabay_licence: string; audio_note: string; motion_note: string;
    };
  });
}

export function mediaLibraryDownloadUrl(itemId: string): string {
  return `/api/media-library/${encodeURIComponent(itemId)}/download`;
}

export async function fetchClipLibrary(clipId: string): Promise<{ library: LibraryRecord }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/library`);
  return data as { library: LibraryRecord };
}

export async function addClipLibraryItem(
  clipId: string,
  body: { kind: string; item_id?: string; style?: string; position?: string; start_sec?: number; duration_sec?: number; volume?: number },
): Promise<{ library: LibraryRecord }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/library/add`, { method: 'POST', body: JSON.stringify(body) });
  return data as { library: LibraryRecord };
}

export async function removeClipLibraryItem(clipId: string, entryId: string): Promise<{ library: LibraryRecord }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/library/${encodeURIComponent(entryId)}`, { method: 'DELETE' });
  return data as { library: LibraryRecord };
}

export async function applyClipLibrary(
  clipId: string,
): Promise<{ job_id: string; queue_position: number; status: string }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/library/apply`, { method: 'POST' });
  return data as { job_id: string; queue_position: number; status: string };
}

export async function undoClipLibrary(clipId: string): Promise<{ undone: boolean; original_clip: RenderedClip }> {
  const data = await authenticatedFetch(`/api/clips/${clipId}/library/undo`, { method: 'POST' });
  return data as { undone: boolean; original_clip: RenderedClip };
}

export async function fetchProjectLibrary(id: string): Promise<{ library: LibraryRecord }> {
  const data = await authenticatedFetch(`/api/projects/${id}/library`);
  return data as { library: LibraryRecord };
}

export async function addProjectLibraryItem(
  id: string,
  body: { kind: string; item_id?: string; style?: string; position?: string; start_sec?: number; duration_sec?: number; volume?: number },
): Promise<{ library: LibraryRecord }> {
  const data = await authenticatedFetch(`/api/projects/${id}/library/add`, { method: 'POST', body: JSON.stringify(body) });
  return data as { library: LibraryRecord };
}

export async function removeProjectLibraryItem(id: string, entryId: string): Promise<{ library: LibraryRecord }> {
  const data = await authenticatedFetch(`/api/projects/${id}/library/${encodeURIComponent(entryId)}`, { method: 'DELETE' });
  return data as { library: LibraryRecord };
}

export async function applyProjectLibrary(
  id: string,
): Promise<{ job_id: string; queue_position: number; status: string }> {
  const data = await authenticatedFetch(`/api/projects/${id}/library/apply`, { method: 'POST' });
  return data as { job_id: string; queue_position: number; status: string };
}

export async function acceptProjectLibrary(id: string): Promise<{ library: LibraryRecord }> {
  const data = await authenticatedFetch(`/api/projects/${id}/library/accept`, { method: 'POST' });
  return data as { library: LibraryRecord };
}

export async function discardProjectLibrary(id: string): Promise<{ discarded: boolean }> {
  const data = await authenticatedFetch(`/api/projects/${id}/library/discard`, { method: 'POST' });
  return data as { discarded: boolean };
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

// --- Hybrid STT / Scribe settings (admin) ---
// All plans include all languages (user decision 2026-11-25):
// free_languages below is the list the server returns (every
// language) and is never used to restrict anyone. The key is
// stored encrypted server-side and is never returned by the API.
export type ScribeSettings = {
  enabled: boolean; configured: boolean; api_key_hint: string; api_key_from_env: boolean;
  scribe_model: string; scribe_models: string[];
  max_scribe_minutes_per_user_per_day: number;
  max_scribe_minutes_global_per_day: number; alert_cooldown_hours: number;
  credits_per_minute: number; free_languages: string[]; paid_plans: string[];
  standard_name: string; pro_name: string;
};

export async function fetchScribeSettings(): Promise<ScribeSettings> {
  const r = await fetch(`${API}/api/admin/scribe/settings`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load Scribe settings (${r.status})`));
  return data as ScribeSettings;
}

export async function adminUpdateScribe(body: {
  enabled?: boolean; scribe_model?: string; api_key?: string; clear_api_key?: boolean;
  max_scribe_minutes_per_user_per_day?: number;
  max_scribe_minutes_global_per_day?: number; alert_cooldown_hours?: number;
  standard_name?: string; pro_name?: string;
}): Promise<ScribeSettings> {
  const r = await fetch(`${API}/api/admin/scribe/settings`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save Scribe settings (${r.status})`));
  return data as ScribeSettings;
}

export async function adminTestScribe(): Promise<{ ok: boolean; detail: string; remaining_characters: number | null }> {
  const r = await fetch(`${API}/api/admin/scribe/test`, {
    method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: '{}',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Scribe test failed (${r.status})`));
  return data as { ok: boolean; detail: string; remaining_characters: number | null };
}

export async function fetchScribeUsage(): Promise<{
  date: string; users: Record<string, number>; global_minutes_today: number;
  max_scribe_minutes_per_user_per_day: number; max_scribe_minutes_global_per_day: number;
  credits_per_minute: number;
  alerts: { ts: number; kind: string; detail: string; at: string }[];
}> {
  const r = await fetch(`${API}/api/admin/scribe/usage`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load Scribe usage (${r.status})`));
  return data as {
    date: string; users: Record<string, number>; global_minutes_today: number;
    max_scribe_minutes_per_user_per_day: number; max_scribe_minutes_global_per_day: number;
    credits_per_minute: number;
    alerts: { ts: number; kind: string; detail: string; at: string }[];
  };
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

// --- Anti-cheat (admin, redesign 2026-11-27) ---
// Points go to the ACTOR (IP/device), never the target account.
// A wrong password is a progressive lock only — never a ban.
// A permanent ban is admin-only with a required reason, never
// automatic. All rows below are Supabase rows (id + created_at plus
// the fields named); the admin summary nests them under
// thresholds / totals / flagged / active_blocks / suspensions /
// bans / open_flags / recent_events / recent_audit.
export type AnticheatThresholds = {
  flag_points: number; block_points: number; block_hours: number; ban_limit: number;
  ban_cache_ttl_seconds?: number; ban_cache_ttl_min?: number; ban_cache_ttl_max?: number;
};
// A points event, as stored: one row per signal. recent_events in
// the summary is this same shape (newest first).
export type AnticheatEvent = {
  id?: number; created_at?: string;
  actor_ip: string | null; actor_device_id: string | null;
  account_email: string | null; rule: string; points: number;
  evidence: string | null; source: string | null;
};
// A flagged actor: identity is "ip:1.2.3.4" or "device:<id>",
export type AnticheatFlag = { identity: string; score: number; flags: string[]; blocked_until: number | null };
export type AnticheatBlock = { identity: string; score?: number; blocked_until: string | null; reason?: string };
export type AnticheatSuspension = {
  id: number; email: string; reason: string; evidence: string | null;
  status: 'pending_review' | 'confirmed' | 'lifted';
  created_by: string | null; review_due_at: string | null;
  decided_at: string | null; decided_by: string | null; created_at?: string;
};
export type AnticheatBan = {
  id: number; email: string; reason: string; banned_by: string | null;
  status: 'active' | 'lifted'; created_at?: string;
};
export type AnticheatOpenFlag = {
  id: number; actor_ip: string | null; actor_device_id: string | null;
  account_email: string | null; rule: string; reason: string | null;
  evidence: string | null; status: 'open' | 'resolved';
  created_by: string | null; created_at?: string;
  resolved_at: string | null; resolved_by: string | null;
};
export type AnticheatAuditEntry = {
  id?: number; created_at?: string;
  actor: string | null; action: string; target: string | null;
  detail: string | null; admin_email: string | null;
};
export type AnticheatSummary = {
  thresholds: AnticheatThresholds;
  min_ban_limit: number; max_ban_limit: number;
  totals: {
    events_total: number; events_today: number; flagged: number; active_blocks: number;
    pending_suspensions: number; active_bans: number; open_flags: number;
  };
  flagged: AnticheatFlag[];
  active_blocks: AnticheatBlock[];
  suspensions: AnticheatSuspension[];
  bans: AnticheatBan[];
  open_flags: AnticheatOpenFlag[];
  recent_events: AnticheatEvent[];
  recent_audit: AnticheatAuditEntry[];
};

export async function fetchAnticheatSettings(): Promise<AnticheatThresholds> {
  const r = await fetch(`${API}/api/admin/anticheat/settings`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load anti-cheat settings (${r.status})`));
  return data as AnticheatThresholds;
}

/** Save thresholds. `confirm: true` is REQUIRED — without it the
 *  server answers 422. ban_limit below 2 is also a 422. Returns
 *  the saved thresholds. */
export async function adminUpdateAnticheatSettings(
  patch: Partial<AnticheatThresholds> & { confirm: true },
): Promise<AnticheatThresholds> {
  const r = await fetch(`${API}/api/admin/anticheat/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not save anti-cheat settings (${r.status})`));
  return data as AnticheatThresholds;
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

export async function fetchAnticheatFlags(limit = 100): Promise<AnticheatOpenFlag[]> {
  const r = await fetch(`${API}/api/admin/anticheat/flags?limit=${limit}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load flags (${r.status})`));
  return ((data as { flags?: AnticheatOpenFlag[] }).flags ?? []) as AnticheatOpenFlag[];
}

export async function fetchAnticheatSuspensions(limit = 100): Promise<AnticheatSuspension[]> {
  const r = await fetch(`${API}/api/admin/anticheat/suspensions?limit=${limit}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load suspensions (${r.status})`));
  return ((data as { suspensions?: AnticheatSuspension[] }).suspensions ?? []) as AnticheatSuspension[];
}

export async function fetchAnticheatBans(limit = 100): Promise<AnticheatBan[]> {
  const r = await fetch(`${API}/api/admin/anticheat/bans?limit=${limit}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load bans (${r.status})`));
  return ((data as { bans?: AnticheatBan[] }).bans ?? []) as AnticheatBan[];
}

export async function fetchAnticheatAudit(limit = 100): Promise<AnticheatAuditEntry[]> {
  const r = await fetch(`${API}/api/admin/anticheat/audit?limit=${limit}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load audit log (${r.status})`));
  return ((data as { audit?: AnticheatAuditEntry[] }).audit ?? []) as AnticheatAuditEntry[];
}

async function adminAnticheatPost(path: string, body: Record<string, unknown>): Promise<Record<string, unknown>> {
  const r = await fetch(`${API}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Request failed (${r.status})`));
  return data as Record<string, unknown>;
}

export async function adminUnblockIdentity(identity: string): Promise<string> {
  const data = await adminAnticheatPost('/api/admin/anticheat/unblock', { identity });
  return String(data.detail ?? 'Unblocked.');
}

/** One-click Unlock: clear an account's login lock + failure
 *  counters. 404 when there is no lock for that email. */
export async function adminUnlockAccount(email: string): Promise<string> {
  const data = await adminAnticheatPost('/api/admin/anticheat/unlock', { email });
  return String(data.detail ?? 'Unlocked.');
}

/** Suspend an account pending review. Reason is required
 *  (server enforces it); login is blocked until the admin decides. */
export async function adminSuspendAccount(email: string, reason: string, evidence?: string): Promise<AnticheatSuspension> {
  const data = await adminAnticheatPost('/api/admin/anticheat/suspend', {
    email, reason, ...(evidence ? { evidence } : {}),
  });
  return data.suspension as AnticheatSuspension;
}

/** Decide a pending suspension: "lift" (login works again) or
 *  "confirm" (the suspension stands). */
export async function adminDecideSuspension(suspensionId: number, decision: 'lift' | 'confirm'): Promise<AnticheatSuspension> {
  const data = await adminAnticheatPost('/api/admin/anticheat/unsuspend', { suspension_id: suspensionId, decision });
  return data.suspension as AnticheatSuspension;
}

/** Ban an account. Reason is REQUIRED — the call must not be made
 *  without one. Applies the full ban effects (subscription +
 *  autopay stopped, API keys and scheduled posts revoked). */
export async function adminBanAccount(email: string, reason: string): Promise<{ ban: AnticheatBan; effects: unknown }> {
  const data = await adminAnticheatPost('/api/admin/anticheat/ban', { email, reason });
  return { ban: data.ban as AnticheatBan, effects: data.effects };
}

/** Unban: clears every active block, counter and flag for the
 *  account in one audited action. */
export async function adminUnbanAccount(email: string): Promise<string> {
  const data = await adminAnticheatPost('/api/admin/anticheat/unban', { email });
  return String(data.detail ?? 'Unbanned.');
}

export async function adminResolveFlag(flagId: number): Promise<AnticheatOpenFlag> {
  const r = await fetch(`${API}/api/admin/anticheat/flags/${flagId}/resolve`, {
    method: 'POST', credentials: 'include',
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Resolve failed (${r.status})`));
  return (data as { flag: AnticheatOpenFlag }).flag;
}

// (Ban / unban from the Users page live further down in this file
// — adminBanUser / adminUnbanUser — same ban, same required reason.)

// --- Admin TOTP (optional 2FA, default off) ----------------------------
// The secret is shown ONCE by setup() — the admin must save it in
// their authenticator app right away; it is never returned again.
// Enable verifies one 6-digit code against the stored secret.
export async function fetchTotpStatus(): Promise<{ enabled: boolean }> {
  const r = await fetch(`${API}/api/admin/totp/status`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not load 2FA status (${r.status})`));
  return data as { enabled: boolean };
}

export async function adminTotpSetup(): Promise<{ secret: string; otpauth_url: string }> {
  const r = await fetch(`${API}/api/admin/totp/setup`, { method: 'POST', credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `2FA setup failed (${r.status})`));
  return data as { secret: string; otpauth_url: string };
}

export async function adminTotpEnable(code: string): Promise<{ detail: string }> {
  const r = await fetch(`${API}/api/admin/totp/enable`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ code }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not enable 2FA (${r.status})`));
  return data as { detail: string };
}

export async function adminTotpDisable(): Promise<{ detail: string }> {
  const r = await fetch(`${API}/api/admin/totp/disable`, { method: 'POST', credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Could not disable 2FA (${r.status})`));
  return data as { detail: string };
}

// (The device unbind request lives with the device section below
// — requestDeviceUnbind posts to /api/user/device/request-unbind.)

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
  animation: 'none' | 'word_highlight' | 'fade_in';
};

export type CaptionLineWord = { start: number; end: number; word: string };
export type CaptionLine = { start: number; end: number; text: string; words: CaptionLineWord[] };

export async function fetchCaptionStyle(): Promise<CaptionStyle & { word_captions_enabled: boolean; virality_enabled: boolean }> {
  // 5-minute cache (self-429 fix): admin-managed style defaults that
  // change rarely (an admin edit shows within 5 minutes).
  return cachedCall('caption-style', STABLE_TTL_MS, async () => {
    return (await fetch(`${API}/api/caption-style`, { cache: 'no-store' }).then(async (r) => {
      if (!r.ok) throw new Error(`Caption style request failed: ${r.status}`);
      return r.json();
    })) as CaptionStyle & { word_captions_enabled: boolean; virality_enabled: boolean };
  });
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

export async function fetchCaptionLines(clipId: string): Promise<{ lines: CaptionLine[]; style: CaptionStyle; caption_mode: string; caption_fallback: string; caption_font_status: string; caption_font_note: string; word_captions_enabled: boolean }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/caption-lines`)) as { lines: CaptionLine[]; style: CaptionStyle; caption_mode: string; caption_fallback: string; caption_font_status: string; caption_font_note: string; word_captions_enabled: boolean };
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

// --- Smart reframe (Phase 4): face tracking / manual crop / layouts --
// User-facing copy says "face tracking" / "smart reframe" only.
// Modes: center | face_track | manual | two_person | fit_blur. A
// manual single centre is a static crop (no gate); face_track,
// two_person and manual WITH keyframes (a moving crop) need the
// Studio Pro plan or above — the server enforces it (422) and the
// UI only hides or locks the controls.
export type ReframeMode = 'center' | 'face_track' | 'manual' | 'two_person' | 'fit_blur';

export type ReframeKeyframe = { t: number; center_x: number; center_y: number; center_x2?: number };

export type ReframeAnalysis = {
  keyframes: ReframeKeyframe[];
  frames_checked: number; frames_with_face: number; face_ratio: number;
  fallback: string | null; fallback_reason: string;
  two_person: boolean; two_person_suggested: boolean;
  two_person_centres: { a: number; b: number } | null;
  content_type: string; recommended_mode: string;
  analysis_seconds: number; seconds_per_video_minute: number;
  truncated: boolean; cuts: number[];
  speaker_available: boolean; speaker_preferred: boolean; speaker_note: string;
  audio_speech_fraction: number; samples: number;
};

export type ReframeSpec = {
  clip_id: string; mode: ReframeMode;
  manual_center_x: number | null; manual_center_y: number | null;
  keyframes: ReframeKeyframe[]; two_person: boolean;
  fallback: string | null; fallback_reason: string;
  tracked: boolean; analysis: ReframeAnalysis | null;
  updated_at: string | null;
  /** Whether the caller's plan includes face tracking (server-side). */
  plan_face_tracking?: boolean;
};

export type ReframeSaveBody = {
  mode: ReframeMode;
  manual_center_x?: number | null; manual_center_y?: number | null;
  keyframes?: ReframeKeyframe[]; two_person?: boolean;
};

export async function fetchReframe(clipId: string): Promise<ReframeSpec> {
  return (await authenticatedFetch(`/api/clips/${clipId}/reframe`)) as ReframeSpec;
}

export async function saveReframe(clipId: string, body: ReframeSaveBody): Promise<ReframeSpec> {
  return (await authenticatedFetch(`/api/clips/${clipId}/reframe`, {
    method: 'POST',
    body: JSON.stringify(body),
  })) as ReframeSpec;
}

export async function analyzeReframe(
  clipId: string,
): Promise<{ job: JobProgress; queue_position: number; clip: RenderedClip; reused?: boolean }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/reframe/analyze`, {
    method: 'POST',
  })) as { job: JobProgress; queue_position: number; clip: RenderedClip; reused?: boolean };
}

export type ReframePreview = {
  clip_id: string; preview_url: string;
  width: number; height: number; duration_sec: number; size_bytes: number; has_audio: boolean;
};

export async function previewReframe(clipId: string): Promise<ReframePreview> {
  return (await authenticatedFetch(`/api/clips/${clipId}/reframe/preview`, {
    method: 'POST',
  })) as ReframePreview;
}

export async function renderReframe(
  clipId: string,
): Promise<{ job: JobProgress; queue_position: number; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/reframe/render`, {
    method: 'POST',
  })) as { job: JobProgress; queue_position: number; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo };
}

export type ReframeAccuracyRow = {
  clip_id: string; project_id: string | null; title: string | null;
  mode: string; tracked: boolean;
  frames_checked: number; frames_with_face: number; face_ratio: number;
  fallback: string | null; fallback_reason: string;
  two_person: boolean; two_person_suggested: boolean;
  content_type: string; recommended_mode: string;
  analysis_seconds: number; seconds_per_video_minute: number;
  truncated: boolean; cuts: number[]; speaker_available: boolean;
  render_seconds: number;
  sample_frames: { t: number; preview_frame_url: string }[];
};

export type ReframeAccuracy = {
  rows: ReframeAccuracyRow[];
  summary: {
    analysed_clips: number; fallback_clips: number; fallback_rate: number;
    two_person_clips: number; avg_analysis_seconds: number;
    avg_seconds_per_video_minute: number; total_render_seconds: number;
  };
};

/** Admin-only accuracy report (cookie session). Sample-frame images
 *  are user-authenticated stills: the page loads each one with the
 *  signed-in user's token (fetchMediaBlob) when one is present. */
export async function fetchReframeAccuracy(): Promise<ReframeAccuracy> {
  const r = await fetch(`${API}/api/admin/reframe/accuracy`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Reframe accuracy request failed (${r.status})`));
  return data as ReframeAccuracy;
}

// --- Caption translation (Phase 5): AI translation of a clip's captions --
// Studio Pro and above only (plans.translation_enabled) — the server
// enforces it (422 naming Studio Pro) and the UI only locks the
// controls. Nothing translates without an explicit user choice: the
// user picks a language and presses "Translate captions". Translated
// captions burn in as sentence captions (no word timestamps) — the
// UI says so, and every translated track carries the label
// "AI translation. Please review before publishing."
export type TranslationSegment = { start: number; end: number; text: string };

export type TranslationRecord = {
  clip_id: string; language: string; source_language: string;
  segments: TranslationSegment[]; status: string;
  tokens_used: number; tokens_estimated: boolean;
  transcript_hash: string; mixed_language: boolean;
  created_at: string | null; updated_at: string | null; edited: boolean;
  ai_label: string;
};

export type TranslationList = { clip_id: string; translations: TranslationRecord[] };

export async function fetchTranslations(clipId: string): Promise<TranslationRecord[]> {
  const data = (await authenticatedFetch(`/api/clips/${clipId}/translations`)) as TranslationList;
  return data.translations ?? [];
}

export async function translateClip(
  clipId: string, targetLanguage: string,
): Promise<{ job: JobProgress | null; queue_position: unknown; clip: RenderedClip; cached?: boolean; reused?: boolean; translation?: TranslationRecord }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/translate`, {
    method: 'POST',
    body: JSON.stringify({ target_language: targetLanguage }),
  })) as { job: JobProgress | null; queue_position: unknown; clip: RenderedClip; cached?: boolean; reused?: boolean; translation?: TranslationRecord };
}

export async function fetchTranslation(clipId: string, language: string): Promise<TranslationRecord> {
  return (await authenticatedFetch(`/api/clips/${clipId}/translations/${encodeURIComponent(language)}`)) as TranslationRecord;
}

export async function saveTranslationLines(
  clipId: string, language: string, lines: { start: number; end: number; text: string; words?: { start: number; end: number; word: string }[] }[],
): Promise<{ clip_id: string; language: string; translation: TranslationRecord }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/translations/${encodeURIComponent(language)}/lines`, {
    method: 'POST',
    body: JSON.stringify({ lines }),
  })) as { clip_id: string; language: string; translation: TranslationRecord };
}

/** SRT download URL for one translation track — fetch it with
 *  fetchMediaBlob (it needs the signed-in user's token). */
export function translationSrtUrl(clipId: string, language: string): string {
  return `/api/clips/${clipId}/translations/${encodeURIComponent(language)}/srt`;
}

export async function renderTranslation(
  clipId: string, language: string,
): Promise<{ job: JobProgress; queue_position: unknown; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/translations/${encodeURIComponent(language)}/render`, {
    method: 'POST',
  })) as { job: JobProgress; queue_position: unknown; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo };
}

export type TranslationSettings = { weekly_token_cap: number };

export async function fetchTranslationSettings(): Promise<TranslationSettings> {
  const r = await fetch(`${API}/api/admin/translation/settings`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Translation settings request failed (${r.status})`));
  return data as TranslationSettings;
}

export async function updateTranslationSettings(patch: { weekly_token_cap?: number }): Promise<TranslationSettings> {
  const r = await fetch(`${API}/api/admin/translation/settings`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update translation settings failed (${r.status})`));
  return data as TranslationSettings;
}

export type TranslationUsageRow = {
  user_email: string; week_start: string; tokens_used: number;
  weekly_token_cap: number; tokens_remaining: number;
};

export type TranslationUsage = {
  rows: TranslationUsageRow[]; weekly_token_cap: number;
  users: number; tokens_used: number;
};

export async function fetchTranslationUsage(): Promise<TranslationUsage> {
  const r = await fetch(`${API}/api/admin/translation/usage`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Translation usage request failed (${r.status})`));
  return data as TranslationUsage;
}

// --- Stock B-roll (Phase 5): short stock-video inserts over a clip --
// Studio Pro and above only (plans.broll_enabled) — the server
// enforces it (422 naming Studio Pro) and the UI only locks the
// controls. B-roll is OFF by default per clip: nothing is suggested
// or overlaid until the user turns it on for that clip and picks
// options. Stock search and download happen server-side only — the
// API keys never reach the browser. Every chosen option carries its
// source, author and URL, and the UI shows the credit line
// ("Video by {author} on Pixabay/Pexels"). A slot with no stock
// result is shown with its plain skip_reason — that moment keeps
// the original footage.

export type BrollOption = {
  provider: string; stock_id: string; preview_url: string; download_url: string;
  page_url: string; author: string; width: number; height: number; duration_sec: number;
};

export type BrollSlot = {
  id: string; start: number; end: number; keyword: string; duration_sec: number;
  status: 'suggested' | 'chosen' | 'removed' | 'skipped_no_result';
  options: BrollOption[]; chosen_option: number | null; chosen: BrollOption | null;
  skip_reason: string | null;
};

export type BrollRecord = {
  clip_id: string; enabled: boolean; slots: BrollSlot[];
  suggestions_source: string | null; transcript_hash: string | null;
  created_at: string | null; updated_at: string | null;
  plan_broll?: boolean;
};

export async function fetchBroll(clipId: string): Promise<BrollRecord> {
  return (await authenticatedFetch(`/api/clips/${clipId}/broll`)) as BrollRecord;
}

export async function setBrollEnabled(clipId: string, enabled: boolean): Promise<BrollRecord> {
  return (await authenticatedFetch(`/api/clips/${clipId}/broll/enable`, {
    method: 'POST',
    body: JSON.stringify({ enabled }),
  })) as BrollRecord;
}

export async function suggestBroll(
  clipId: string,
): Promise<{ job: JobProgress | null; queue_position: unknown; clip: RenderedClip; cached?: boolean; reused?: boolean; broll?: BrollRecord }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/broll/suggest`, {
    method: 'POST',
  })) as { job: JobProgress | null; queue_position: unknown; clip: RenderedClip; cached?: boolean; reused?: boolean; broll?: BrollRecord };
}

export async function chooseBrollOption(
  clipId: string, slotId: string, optionIndex: number,
): Promise<{ clip_id: string; broll: BrollRecord }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/broll/slots/${encodeURIComponent(slotId)}/choose`, {
    method: 'POST',
    body: JSON.stringify({ option_index: optionIndex }),
  })) as { clip_id: string; broll: BrollRecord };
}

export async function removeBrollSlot(
  clipId: string, slotId: string,
): Promise<{ clip_id: string; broll: BrollRecord }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/broll/slots/${encodeURIComponent(slotId)}/remove`, {
    method: 'POST',
  })) as { clip_id: string; broll: BrollRecord };
}

export async function renderBroll(
  clipId: string,
): Promise<{ job: JobProgress; queue_position: unknown; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo }> {
  return (await authenticatedFetch(`/api/clips/${clipId}/broll/render`, {
    method: 'POST',
  })) as { job: JobProgress; queue_position: unknown; clip: RenderedClip; estimated_minutes?: number; quality_multiplier?: number; quality?: QualityInfo };
}

export type BrollSettings = { max_slots: number; min_slot_sec: number; max_slot_sec: number; cache_ttl_sec: number };

export async function fetchBrollSettings(): Promise<BrollSettings> {
  const r = await fetch(`${API}/api/admin/broll/settings`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `B-roll settings request failed (${r.status})`));
  return data as BrollSettings;
}

export async function updateBrollSettings(patch: Partial<BrollSettings>): Promise<BrollSettings> {
  const r = await fetch(`${API}/api/admin/broll/settings`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(patch),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Update B-roll settings failed (${r.status})`));
  return data as BrollSettings;
}

export type BrollProviderStatus = {
  provider: string; name: string; configured: boolean;
  licence: string; rate_limit: string; key_note: string;
};

export type BrollProviders = {
  providers: Record<string, BrollProviderStatus>;
  cache: { keywords_cached: number; files: number; bytes: number; ttl_sec: number };
};

export async function fetchBrollProviders(): Promise<BrollProviders> {
  const r = await fetch(`${API}/api/admin/broll/providers`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `B-roll providers request failed (${r.status})`));
  return data as BrollProviders;
}

/** The credit line for a chosen stock option — "Video by {author} on Pixabay/Pexels". */
export function brollCreditLine(option: BrollOption): string {
  const name = option.provider === 'pexels' ? 'Pexels' : option.provider === 'pixabay' ? 'Pixabay' : option.provider;
  return `Video by ${option.author || 'Unknown'} on ${name}`;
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
  transition?: string;
  status: string;
  duration_sec: number;
  width: number;
  height: number;
  size_bytes: number;
  has_audio: boolean;
  video_url: string;
  srt_url: string;
  thumbnail_url: string;
  created_at: string;
};

export async function combineClips(
  id: string,
  body: { clip_ids: string[]; title?: string; transition?: string },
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

/** Ask the admin to unbind a device that is linked to ANOTHER
 *  account, so this account can use it (anti-cheat redesign
 *  2026-11-27). Nothing is unbound here — the admin decides. The
 *  device stays linked until the admin approves it. */
export async function requestDeviceUnbind(deviceId: string, reason?: string): Promise<string> {
  const data = (await authenticatedFetch('/api/user/device/request-unbind', {
    method: 'POST',
    body: JSON.stringify({ device_id: deviceId, ...(reason ? { reason } : {}) }),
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

// --- Caption fonts: per-language font picker -------------------------------
// The renderer burns captions in with the language's font (see
// backend/app/captions.py font_for_language), so changing a language's
// font here changes every future render in that language. Fonts are
// ordered recommended-first by the server; the picker re-sorts
// defensively so Recommended always shows first.
export type CaptionLanguageFont = {
  file: string; family: string; weight: number;
  recommended: boolean; libass_factor: number;
};

export type LanguageFontsResponse = {
  code: string; sample: string; fonts: CaptionLanguageFont[];
};

/** Public URL of a font file, for @font-face preview loading. */
export function captionFontUrl(file: string): string {
  return `${API}/api/captions/fonts/${encodeURIComponent(file)}`;
}

export async function fetchLanguageFonts(code: string): Promise<LanguageFontsResponse> {
  const r = await fetch(`${API}/api/captions/languages/${encodeURIComponent(code)}/fonts`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Caption fonts request failed (${r.status})`));
  return data as LanguageFontsResponse;
}

/** How burned-in captions render for one language code, from the
 *  backend resolver (GET /api/captions/font-status). `status` is
 *  "native" (own font), "script" (shared-script fallback font) or
 *  "unsupported" (no burned-in captions, SRT only); `message` is the
 *  plain reason for the last two. No sample text is sent, so the
 *  answer is the deterministic language-table answer. */
export type CaptionFontStatusResponse = {
  code: string; name: string; status: string; font_family: string; message: string;
};

export async function fetchCaptionFontStatus(code: string): Promise<CaptionFontStatusResponse> {
  const r = await fetch(`${API}/api/captions/font-status?code=${encodeURIComponent(code)}`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Caption font status request failed (${r.status})`));
  return data as CaptionFontStatusResponse;
}

export async function adminSetLanguageFont(code: string, fontFile: string): Promise<CaptionLanguage> {
  const r = await fetch(`${API}/api/admin/captions/languages/${encodeURIComponent(code)}/font`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ font_file: fontFile }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Set language font failed (${r.status})`));
  return data as CaptionLanguage;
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
  // Queue position (benchmark3 safeguard d): 0 = running now,
  // N >= 2 = Nth in line, null = terminal / not queued.
  queue_position?: number | null;
  forced_language?: string | null;
  needs_language_choice?: boolean | null;
  language?: string | null;
  language_probability?: number | null;
  // Pro wait: set while a Pro job is paused waiting for Pro
  // (reason + waiting-since); null otherwise.
  pro_wait?: { reason: string; since: number } | null;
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
 *  the video. A 429 means the 5-uploads-per-hour limit was hit.
 *  `workspaceId` (Phase 7) sends the workspace_id form field, so the
 *  video lands in that workspace — the server re-checks membership
 *  and role (Editor+) and answers 403/404 honestly when the caller
 *  may not upload there. Without it the video lands in the caller's
 *  personal workspace. */
export async function uploadVideo(
  file: File,
  opts: { name?: string; planSlug?: string; workspaceId?: string } = {},
  onProgress?: (loaded: number, total: number) => void,
): Promise<UploadResult> {
  const { authHeaders } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  const form = new FormData();
  form.append('file', file);
  if (opts.name) form.append('name', opts.name);
  form.append('plan_slug', opts.planSlug ?? 'starter');
  if (opts.workspaceId) form.append('workspace_id', opts.workspaceId);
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

/** Chunked / resumable upload: the file is split into ~5 MB chunks
 *  and each chunk is uploaded and confirmed separately, so a dropped
 *  connection on slow mobile data only loses the chunk in flight —
 *  the upload resumes from the last confirmed chunk instead of
 *  restarting from zero. Each chunk is retried (3 attempts, backoff);
 *  a 401 refreshes the session once and retries the chunk, so a
 *  long upload survives the access token expiring mid-way. When the
 *  server has no chunk support (404/405 on init — an older backend),
 *  it falls back to the single-POST uploadVideo above. On any failure
 *  after init, the thrown error carries `uploadId` + `received`, so
 *  the form can offer Resume instead of starting over. */
export const CHUNKED_UPLOAD_CHUNK_SIZE = 5 * 1024 * 1024;
const CHUNKED_MAX_ATTEMPTS = 3;

export type ChunkedUploadSession = {
  upload_id: string; filename: string; total_size: number;
  chunk_size: number; total_chunks: number; received: number[];
  completed: boolean;
};

export type ChunkedUploadError = Error & {
  uploadId?: string; received?: number[];
  /** HTTP status when the SERVER answered with an error (4xx/5xx).
   *  Absent when the connection itself dropped (fetch threw) — the
   *  form uses this to tell a server error from a dropped
   *  connection, so a server reason is shown as itself instead of
   *  being mislabelled "Connection dropped". */
  status?: number;
};

function chunkedError(message: string, uploadId?: string, received?: number[], status?: number): ChunkedUploadError {
  const e = new Error(message) as ChunkedUploadError;
  if (uploadId) e.uploadId = uploadId;
  if (received) e.received = received;
  if (status !== undefined) e.status = status;
  return e;
}

/** HTTP status of the underlying failure, when the server answered
 *  (an ApiError). Undefined when the connection dropped before any
 *  answer (a TypeError from fetch). */
function chunkedErrorStatus(e: unknown): number | undefined {
  return e instanceof ApiError ? e.status : undefined;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function putChunk(
  uploadId: string, index: number, blob: Blob, attempt = 0,
): Promise<ChunkedUploadSession> {
  const { authHeaders, refreshSession } = await import('./auth');
  const { deviceHeaders } = await import('./device');
  let r: Response;
  try {
    r = await fetch(`${API}/api/upload/chunks/${encodeURIComponent(uploadId)}/${index}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/octet-stream',
        ...deviceHeaders(),
        ...authHeaders(),
      },
      body: blob,
    });
  } catch {
    // Network error (dropped connection): retry with backoff.
    if (attempt + 1 < CHUNKED_MAX_ATTEMPTS) {
      await sleep(800 * 2 ** attempt);
      return putChunk(uploadId, index, blob, attempt + 1);
    }
    throw new Error('Connection dropped while uploading. Your progress is saved — resume to continue.');
  }
  if (r.status === 401) {
    // The token expired mid-upload: refresh once and retry the chunk.
    const refreshed = await refreshSession();
    if (refreshed && attempt + 1 < CHUNKED_MAX_ATTEMPTS) {
      return putChunk(uploadId, index, blob, attempt + 1);
    }
    throw new ApiError(401, 'Your session expired. Sign in again.');
  }
  if (r.status === 429 || r.status >= 500) {
    if (attempt + 1 < CHUNKED_MAX_ATTEMPTS) {
      await sleep(800 * 2 ** attempt);
      return putChunk(uploadId, index, blob, attempt + 1);
    }
    const data = await r.json().catch(() => ({}));
    throw new ApiError(r.status, errorDetail(data, `Upload failed (${r.status})`));
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Upload failed (${r.status})`));
  return data as ChunkedUploadSession;
}

/** Complete a chunked upload, retrying a dropped connection the way
 *  putChunk does (3 attempts, backoff). /complete is idempotent
 *  server-side — it returns the stored result when the session is
 *  already complete — so retrying it is safe, and it is the only
 *  call that turns saved chunks into a project. Without the retry,
 *  a connection drop at the very end left an all-chunks-saved upload
 *  paused forever: every chunk was on the server, but the one call
 *  that finishes the upload had failed once and was never retried.
 *  Retryable: a network failure (fetch threw) or a 429 / 5xx. A
 *  4xx other than 401/429 (bad request, missing chunk) is final —
 *  the server's answer stands. A 401 is handled by
 *  authenticatedFetch itself (token refresh, once). */
async function completeChunkedUpload(uploadId: string, attempt = 0): Promise<UploadResult> {
  try {
    return (await authenticatedFetch(`/api/upload/chunks/${encodeURIComponent(uploadId)}/complete`, {
      method: 'POST',
    })) as UploadResult;
  } catch (e) {
    const retryable = e instanceof TypeError
      || (e instanceof ApiError && (e.status === 429 || e.status >= 500));
    if (retryable && attempt + 1 < CHUNKED_MAX_ATTEMPTS) {
      await sleep(800 * 2 ** attempt);
      return completeChunkedUpload(uploadId, attempt + 1);
    }
    throw e;
  }
}

export async function uploadVideoChunked(
  file: File,
  opts: { name?: string; planSlug?: string; workspaceId?: string; resumeUploadId?: string } = {},
  onProgress?: (loaded: number, total: number) => void,
): Promise<UploadResult> {
  const total = file.size;
  // Resume: ask the server which chunks are already confirmed.
  // Fresh upload: init a session (validates the file + plan cap
  // up front, before any byte is sent).
  let session: ChunkedUploadSession;
  try {
    if (opts.resumeUploadId) {
      session = (await authenticatedFetch(`/api/upload/chunks/${encodeURIComponent(opts.resumeUploadId)}`)) as ChunkedUploadSession;
      if (session.total_size !== total) {
        throw new Error('This upload cannot be resumed — start a new upload.');
      }
      if (session.completed) {
        // The server already finished this upload and the /complete
        // answer was lost when the connection dropped — fetch the
        // stored result instead of making the user upload again.
        const done = await completeChunkedUpload(session.upload_id);
        onProgress?.(total, total);
        return done;
      }
    } else {
      session = (await authenticatedFetch('/api/upload/chunks/init', {
        method: 'POST',
        body: JSON.stringify({
          filename: file.name,
          content_type: file.type || 'video/mp4',
          total_size: total,
          chunk_size: CHUNKED_UPLOAD_CHUNK_SIZE,
          name: opts.name,
          plan_slug: opts.planSlug ?? 'starter',
          workspace_id: opts.workspaceId,
        }),
      })) as ChunkedUploadSession;
    }
  } catch (e) {
    // An older backend has no chunk endpoints — fall back to the
    // single-POST upload instead of failing the user.
    if (e instanceof ApiError && (e.status === 404 || e.status === 405) && !opts.resumeUploadId) {
      return uploadVideo(file, opts, onProgress);
    }
    throw e;
  }
  const uploadId = session.upload_id;
  const chunkSize = session.chunk_size;
  const received = new Set(session.received);
  const confirmedBytes = () => {
    let n = 0;
    for (const i of received) n += Math.min(chunkSize, total - i * chunkSize);
    return n;
  };
  onProgress?.(confirmedBytes(), total);
  try {
    for (let i = 0; i < session.total_chunks; i++) {
      if (received.has(i)) continue;
      const start = i * chunkSize;
      const end = Math.min(total, start + chunkSize);
      const res = await putChunk(uploadId, i, file.slice(start, end));
      for (const r of res.received) received.add(r);
      onProgress?.(confirmedBytes(), total);
    }
  } catch (e) {
    // Keep the session id on the error so the form can resume, and
    // the server's status when it answered — the form shows a server
    // reason as itself, not as "Connection dropped".
    throw chunkedError(
      e instanceof Error ? e.message : 'Upload failed.',
      uploadId, [...received].sort((a, b) => a - b), chunkedErrorStatus(e),
    );
  }
  try {
    const result = await completeChunkedUpload(uploadId);
    onProgress?.(total, total);
    return result;
  } catch (e) {
    throw chunkedError(
      e instanceof Error ? e.message : 'Upload failed.',
      uploadId, [...received].sort((a, b) => a - b), chunkedErrorStatus(e),
    );
  }
}

/** Abandon a chunked upload session (delete its stored chunks). */
export async function abortChunkedUpload(uploadId: string): Promise<void> {
  await authenticatedFetch(`/api/upload/chunks/${encodeURIComponent(uploadId)}`, { method: 'DELETE' });
}

/** Paste-link import: start importing a video from a link to your
 *  own video (YouTube, Google Drive, or a direct video link).
 *  POST /api/upload/link answers 202 when the link is accepted and
 *  the download has started — poll fetchImportStatus for the real
 *  download progress. It counts as one upload (5/hour), same as a
 *  file upload. A 422 means the link itself is bad (unsupported,
 *  private, or longer than the plan allows). */
export type LinkImportSource = 'youtube' | 'drive' | 'direct';
export type LinkImportStatus = {
  import_id: string;
  status: 'downloading' | 'processing' | 'done' | 'failed';
  source: LinkImportSource;
  title: string | null;
  bytes_downloaded: number;
  total_bytes: number | null;
  error: string | null;
  project_id: string | null;
  job_id: string | null;
};
export type LinkImportResult = {
  import_id: string;
  status: string;
  source: LinkImportSource;
  title: string | null;
};

export async function importVideoLink(
  url: string,
  opts: { name?: string; planSlug?: string; workspaceId?: string } = {},
): Promise<LinkImportResult> {
  return (await authenticatedFetch('/api/upload/link', {
    method: 'POST',
    body: JSON.stringify({
      url,
      name: opts.name,
      plan_slug: opts.planSlug ?? 'starter',
      workspace_id: opts.workspaceId,
    }),
  })) as LinkImportResult;
}

/** Poll one link import's progress (downloaded bytes, then the
 *  project + job once the video lands). Polled every 2 s while an
 *  import runs — it is a plain read, it never burns the upload
 *  limit. */
export async function fetchImportStatus(importId: string): Promise<LinkImportStatus> {
  return (await authenticatedFetch(`/api/imports/${encodeURIComponent(importId)}`)) as LinkImportStatus;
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

export type ReleaseInfo = {
  version: string;
  commit: string | null;
  build_time: string | null;
  deployed_by: string | null;
  file_count: number | null;
  files_sha256: string | null;
  path: string;
  is_current: boolean;
};

export type ReleaseHistoryEntry = {
  id: string;
  kind: 'release';
  event: 'deploy' | 'rollback' | 'auto_rollback' | 'rollback_requested' | 'deploy_failed' | 'watch_passed';
  version: string;
  previous_version: string | null;
  commit: string | null;
  deployed_by: string | null;
  created_at: string;
  note: string;
};

export type ReleasesResponse = {
  configured: boolean;
  detail?: string;
  deploy_root?: string;
  current: ReleaseInfo | null;
  previous: ReleaseInfo | null;
  releases: ReleaseInfo[];
  history: ReleaseHistoryEntry[];
};

export type ReleaseRollbackResult = {
  detail: string;
  version: string;
  status: string;
  log: string;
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

/** Invoices (W4, durable system). One invoice per verified payment
 *  (purchase / top-up / renewal) — created server-side by the
 *  webhook hook, never from the client. Users see only their own;
 *  there is no delete: invoices are permanent records. The
 *  download is a printable HTML invoice (print / save as PDF from
 *  the browser) — no PDF library is in the backend venv. */
export type Invoice = {
  id: number | null;
  invoice_number: string;
  user_email: string;
  user_name: string | null;
  transaction_id: string | null;
  plan_slug: string | null;
  plan_name: string | null;
  billing_period: string | null;
  amount: number;
  currency: string;
  start_date: string | null;
  expiry_date: string | null;
  status: string;
  created_at: string | null;
};

export async function fetchMyInvoices(): Promise<Invoice[]> {
  const data = (await authenticatedFetch('/api/me/invoices')) as { invoices: Invoice[] };
  return data.invoices ?? [];
}

export async function fetchMyInvoice(invoiceNumber: string): Promise<Invoice> {
  const data = (await authenticatedFetch(`/api/me/invoices/${encodeURIComponent(invoiceNumber)}`)) as { invoice: Invoice };
  return data.invoice;
}

/** Download one invoice (printable HTML) with the session token —
 *  a plain link would 401 when auth is on, so this goes through
 *  the same authenticated blob download as project files. */
export async function downloadMyInvoice(invoiceNumber: string): Promise<void> {
  await downloadWithAuth(
    `/api/me/invoices/${encodeURIComponent(invoiceNumber)}/download`,
    `${invoiceNumber}.html`,
  );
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
  /** 80% warning from the server (plans-spec §3): true at/over 80%
   *  of the plan limit, with a human message. False when under 80%
   *  or over quota (over quota has its own block message). */
  storage_warning?: boolean;
  storage_warning_message?: string | null;
  projects: { project_id: string; name: string | null; expires_at: string | null; total_bytes: number }[];
};

/** Storage meter — real on-disk usage vs the plan limit, server-side
 *  (GET /api/me/storage). Deleting a project drops the number
 *  immediately because the server sums real files on every call. */
export async function fetchStorage(): Promise<StorageUsage> {
  return (await authenticatedFetch('/api/me/storage')) as StorageUsage;
}

export async function fetchFlags(): Promise<FeatureFlags> {
  // 5-minute cache (self-429 fix): admin-managed flags that change
  // rarely. The server enforces every flag on each action, so a
  // stale copy only hides or shows a button for up to 5 minutes
  // after an admin toggle — never a permission.
  return cachedCall('flags', STABLE_TTL_MS, async () => {
    const r = await fetch(`${API}/api/flags`, { cache: 'no-store' });
    if (!r.ok) throw new Error(`Flags request failed: ${r.status}`);
    return ((await r.json()) as { flags: FeatureFlags }).flags;
  });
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

export async function adminListReleases(): Promise<ReleasesResponse> {
  const r = await fetch(`${API}/api/admin/releases`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Releases request failed (${r.status})`);
  return data as ReleasesResponse;
}

export async function adminRollbackRelease(version: string): Promise<ReleaseRollbackResult> {
  const r = await fetch(`${API}/api/admin/releases/${encodeURIComponent(version)}/rollback`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ confirm: true }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Release rollback failed (${r.status})`);
  return data as ReleaseRollbackResult;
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
  // 5-second dedupe (self-429 fix): the dashboard mounts three usage
  // readers at once (credits card, usage card, upload form) — they
  // share one in-flight request instead of firing three. The window
  // is 5 s, so a refresh after an upload or render still re-fetches.
  return cachedCall('usage', DEDUPE_TTL_MS, async () => {
    return (await authenticatedFetch('/api/usage')) as UsageSummary;
  });
}

export type MeSettings = { timezone: string; delete_source_after_render: boolean };

export async function fetchMeSettings(): Promise<MeSettings> {
  return (await authenticatedFetch('/api/me/settings')) as MeSettings;
}

export async function updateMeSettings(patch: { timezone?: string; delete_source_after_render?: boolean }): Promise<MeSettings> {
  return (await authenticatedFetch('/api/me/settings', {
    method: 'PUT',
    body: JSON.stringify(patch),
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

/* --- Public API (v1) — STEP 4 (2026-11-25) --------------------------------
 * Self-serve Business API: the customer buys the Business plan
 * themselves, then creates their own key. Admin never adds credits.
 * The master switch ships OFF; when off, /v1 answers 404 and the
 * developer pages show "Developer tools coming soon". */

export type PublicApiStatus = { enabled: boolean; coming_soon_message: string | null };
export async function fetchPublicApiStatus(): Promise<PublicApiStatus> {
  const r = await fetch(`${API}/api/public-api/status`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`Public API status failed (${r.status})`);
  return r.json() as Promise<PublicApiStatus>;
}

export type ApiAccess = { has_access: boolean; is_business: boolean; api_enabled: boolean; plan_slug: string; watermark_mode: string };
export async function fetchApiAccess(): Promise<ApiAccess> {
  return (await authenticatedFetch('/api/me/api-access')) as ApiAccess;
}

export type ApiKeyInfo = { id: string; name: string; prefix: string; scopes: string[]; status: string; owner_email: string; created_at: string | null; last_used_at: string | null; usage_count: number; api_key?: string };
export async function listMyApiKeys(): Promise<ApiKeyInfo[]> {
  return ((await authenticatedFetch('/api/me/api-keys')) as { keys: ApiKeyInfo[] }).keys;
}
export async function createMyApiKey(name: string): Promise<ApiKeyInfo> {
  return (await authenticatedFetch('/api/me/api-keys', { method: 'POST', body: JSON.stringify({ name }) })) as ApiKeyInfo;
}
export async function revokeMyApiKey(id: string): Promise<void> {
  await authenticatedFetch(`/api/me/api-keys/${id}`, { method: 'DELETE' });
}
export async function rotateMyApiKey(id: string): Promise<ApiKeyInfo> {
  return (await authenticatedFetch(`/api/me/api-keys/${id}/rotate`, { method: 'POST' })) as ApiKeyInfo;
}

export type ApiWallet = { email: string; plan_slug: string; plan_name: string; weekly_limit_minutes: number | null; weekly_used_minutes: number; weekly_remaining_minutes: number | null; week_resets_at: string | null; api_minutes_used_this_week: number; api_minutes_used_total: number; api_requests_total: number; topup_minutes: number; topup_expires_at: number | null; app_minutes_used_this_week: number };
export async function fetchMyApiWallet(): Promise<ApiWallet> {
  return (await authenticatedFetch('/api/me/api-wallet')) as ApiWallet;
}

export type ApiAnalytics = { total_requests: number; successful_requests: number; failed_requests: number; error_rate: number; error_codes: Record<string, number>; requests_by_endpoint: Record<string, number>; requests_by_status: Record<string, number>; top_endpoints: { endpoint: string; requests: number }[]; avg_latency_ms: number; p95_latency_ms: number; total_minutes_charged: number; minutes_per_request: number; usage_over_time: { date: string; requests: number; failures: number; minutes: number }[]; busiest_hours_utc: Record<string, number>; busiest_days: Record<string, number>; webhook_deliveries: { total: number; delivered: number; failed: number; recent: Record<string, unknown>[] } };
export async function fetchMyApiAnalytics(): Promise<ApiAnalytics> {
  return (await authenticatedFetch('/api/me/api-analytics')) as ApiAnalytics;
}

export type ApiWebhook = { id: string; url: string; events: string[]; owner_email: string; key_id: string; created_at: string | null; secret_hint: string; deliveries: number; secret?: string };
export async function listMyApiWebhooks(): Promise<ApiWebhook[]> {
  return ((await authenticatedFetch('/api/me/api-webhooks')) as { webhooks: ApiWebhook[] }).webhooks;
}
export async function createMyApiWebhook(url: string, events: string[]): Promise<ApiWebhook> {
  return (await authenticatedFetch('/api/me/api-webhooks', { method: 'POST', body: JSON.stringify({ url, events }) })) as ApiWebhook;
}
export async function deleteMyApiWebhook(id: string): Promise<void> {
  await authenticatedFetch(`/api/me/api-webhooks/${id}`, { method: 'DELETE' });
}

export async function fetchMyApiWatermark(): Promise<{ mode: string }> {
  return (await authenticatedFetch('/api/me/api-watermark')) as { mode: string };
}
export async function setMyApiWatermark(mode: string): Promise<{ mode: string }> {
  return (await authenticatedFetch('/api/me/api-watermark', { method: 'PATCH', body: JSON.stringify({ mode }) })) as { mode: string };
}

export async function fetchPublicOpenApi(): Promise<{ paths: Record<string, Record<string, { summary: string }>> }> {
  const r = await fetch(`${API}/api/developers/openapi.json`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`OpenAPI schema failed (${r.status})`);
  return r.json() as Promise<{ paths: Record<string, Record<string, { summary: string }>> }>;
}

export type PublicApiSettings = { enabled: boolean; pricing: { price_per_minute_inr_paise: number | null; price_per_minute_usd_cents: number | null; currency_note: string; configured: boolean } };
export async function adminPublicApiSettings(): Promise<PublicApiSettings> {
  const r = await fetch(`${API}/api/admin/public-api/settings`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Public API settings failed (${r.status})`);
  return data as PublicApiSettings;
}
export async function adminSetPublicApiSettings(body: { enabled?: boolean; pricing?: Record<string, unknown> }): Promise<PublicApiSettings> {
  const r = await fetch(`${API}/api/admin/public-api/settings`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Public API settings update failed (${r.status})`);
  return data as PublicApiSettings;
}
export async function adminListApiKeys(): Promise<ApiKeyInfo[]> {
  const r = await fetch(`${API}/api/admin/public-api/keys`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `API keys failed (${r.status})`);
  return (data as { keys: ApiKeyInfo[] }).keys;
}
export async function adminSetApiKeyStatus(id: string, status: string, reason: string): Promise<ApiKeyInfo> {
  const r = await fetch(`${API}/api/admin/public-api/keys/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify({ status, reason }) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `API key update failed (${r.status})`);
  return data as ApiKeyInfo;
}
export async function adminRevokeApiKey(id: string, reason: string): Promise<ApiKeyInfo> {
  const r = await fetch(`${API}/api/admin/public-api/keys/${id}/revoke`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include', body: JSON.stringify({ reason }) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `API key revoke failed (${r.status})`);
  return data as ApiKeyInfo;
}
export async function adminRotateApiKey(id: string): Promise<ApiKeyInfo> {
  const r = await fetch(`${API}/api/admin/public-api/keys/${id}/rotate`, { method: 'POST', credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `API key rotate failed (${r.status})`);
  return data as ApiKeyInfo;
}
export async function adminApiAnalytics(): Promise<ApiAnalytics> {
  const r = await fetch(`${API}/api/admin/public-api/analytics`, { credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `API analytics failed (${r.status})`);
  return data as ApiAnalytics;
}

// --- Phase 7: team workspaces (spec docs/phase7-workspaces-spec.md §3) ---
// A workspace is a shared room for a team: projects, processing
// minutes, brand kit and social accounts are shared inside it. Every
// number (seat limit, pool, caps) is resolved server-side — the
// frontend only displays what the server returns. Role-gating in the
// UI only hides buttons; the server is the real gate on every call.

export type WorkspaceRole = 'owner' | 'admin' | 'editor' | 'viewer';

export type Workspace = {
  id: string; name: string; kind: 'personal' | 'team';
  owner_email: string; status: 'active' | 'revoked' | 'deleted';
  /** Server-resolved seat limit: the admin override when set, else
   *  the owner's plan seats. null = unlimited seats. */
  seat_limit: number | null;
  seats_used: number;
  my_role: WorkspaceRole | null;
  my_cap_minutes: number | null;
  my_can_post_social: boolean;
  created_at: string; updated_at: string;
  members?: WorkspaceMember[];
};

/** One row of GET /api/workspaces: personal first, then by
 *  updated_at desc (server-sorted). */
export type WorkspaceSummary = {
  id: string; name: string; kind: 'personal' | 'team';
  my_role: WorkspaceRole; seats_used: number; seat_limit: number | null;
  owner_email: string; member_count: number; status: string;
};

export function seatsLine(seatsUsed: number, seatLimit: number | null): string {
  return seatLimit === null ? 'Unlimited seats' : `${seatsUsed} of ${seatLimit} seats used`;
}

export type WorkspaceMember = {
  email: string; role: WorkspaceRole; can_post_social: boolean;
  cap_minutes: number | null; cap_used: number; cap_remaining: number | null;
  status: 'active' | 'removed'; joined_at: string;
};

export type WorkspaceInvite = {
  id: string; workspace_id: string; workspace_name: string | null;
  email: string; role: 'admin' | 'editor' | 'viewer'; can_post_social: boolean;
  status: 'pending' | 'accepted' | 'revoked' | 'expired';
  invited_by: string; created_at: string; expires_at: string; accepted_at: string | null;
  /** Only on the create response: seats left for the next accept. */
  seats_remaining?: number | null;
};

export type ShareLink = {
  id: string; workspace_id: string; project_id: string;
  project_name: string | null; created_by: string;
  created_at: string; expires_at: string; revoked_at: string | null;
  view_count: number; last_viewed_at: string | null;
};

/** The §4.5 workspace usage shape: the OWNER's pool/week/timezone,
 *  workspace buckets only, live workspace storage, and one row per
 *  member (the rows sum to weekly.used). */
export type WorkspaceUsage = {
  workspace_id: string; workspace_name: string; timezone: string;
  weekly: { used: number; limit: number | null; resets_at: string };
  topup_minutes: number; extra_minutes: number; buckets: MinuteBucket[];
  storage: { used_bytes: number; limit_bytes: number };
  members: { email: string; role: WorkspaceRole; used: number; cap_minutes: number | null; cap_remaining: number | null }[];
};

/** GET /api/workspaces/{id}/summary — the one-call page load (§3.7).
 *  `usage` is null for Editors and Viewers (billing is Owner/Admin
 *  only). The workspace page fetches exactly this plus the project
 *  list — two calls, no per-member or per-project fan-out. */
export type WorkspaceDetail = {
  workspace: Workspace;
  members: WorkspaceMember[];
  usage: WorkspaceUsage | null;
  pending_invites: number;
};

/** The public share view (§7.1): project name + rendered clips with
 *  signed media URLs, nothing else. No member list, no workspace
 *  name, no usage, no analysis, no source video. */
export type PublicShareClip = {
  id: string; title: string | null; duration_sec: number | null;
  video_url: string; srt_url: string | null;
};
export type PublicShareView = {
  project: { id: string; name: string; status: string; duration_sec: number | null };
  clips: PublicShareClip[];
};

// --- Workspaces: CRUD + membership (§3.1) ---

/** The workspace the dashboard upload targets. The switcher in
 *  DashboardNav writes it whenever the user picks a workspace, and
 *  the workspace page writes it from its upload entry — so the
 *  upload form on /dashboard always knows where the video will
 *  land, even though switching is just navigation. Stored in
 *  localStorage (same pattern as the theme / language choices);
 *  the server never trusts it — the upload endpoint re-checks
 *  membership and role (Editor+) before accepting the file. */
const ACTIVE_WORKSPACE_KEY = 'shortsage-active-workspace';

export function getActiveWorkspaceId(): string | null {
  try {
    return window.localStorage.getItem(ACTIVE_WORKSPACE_KEY) || null;
  } catch {
    return null;
  }
}

export function setActiveWorkspaceId(id: string | null): void {
  try {
    if (id) window.localStorage.setItem(ACTIVE_WORKSPACE_KEY, id);
    else window.localStorage.removeItem(ACTIVE_WORKSPACE_KEY);
  } catch {
    /* storage unavailable — the upload falls back to personal. */
  }
}

/** One request per page lifetime: the sidebar and the upload form
 *  both need the workspace list, and the dashboard already fires
 *  enough calls without a duplicate. Cleared by every call that
 *  changes membership (create / delete / transfer / leave), so a
 *  fresh list is fetched right after. */
let workspacesCache: Promise<WorkspaceSummary[]> | null = null;

function clearWorkspacesCache(): void {
  workspacesCache = null;
}

export async function fetchWorkspaces(): Promise<WorkspaceSummary[]> {
  if (!workspacesCache) {
    workspacesCache = authenticatedFetch('/api/workspaces').then(
      (data) => ((data as { workspaces: WorkspaceSummary[] }).workspaces ?? []),
    );
    // A failed fetch must not poison the cache for the session.
    workspacesCache.catch(() => { workspacesCache = null; });
  }
  return workspacesCache;
}

export async function createWorkspace(name: string): Promise<Workspace> {
  const ws = (await authenticatedFetch('/api/workspaces', {
    method: 'POST',
    body: JSON.stringify({ name }),
  })) as Workspace;
  clearWorkspacesCache();
  return ws;
}

export async function fetchWorkspace(id: string): Promise<Workspace> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}`)) as Workspace;
}

export async function fetchWorkspaceSummary(id: string): Promise<WorkspaceDetail> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/summary`)) as WorkspaceDetail;
}

export async function fetchWorkspaceProjects(id: string): Promise<Project[]> {
  return (await authenticatedFetch(`/api/projects?workspace_id=${encodeURIComponent(id)}`)) as Project[];
}

export async function renameWorkspace(id: string, name: string): Promise<Workspace> {
  const ws = (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: JSON.stringify({ name }),
  })) as Workspace;
  clearWorkspacesCache();
  return ws;
}

export async function deleteWorkspace(id: string): Promise<string> {
  const data = (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}`, {
    method: 'DELETE',
    body: JSON.stringify({ confirm: true }),
  })) as { detail?: string };
  clearWorkspacesCache();
  return String(data.detail ?? 'Workspace deleted.');
}

export async function transferWorkspace(id: string, newOwnerEmail: string): Promise<Workspace> {
  const ws = (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/transfer`, {
    method: 'POST',
    body: JSON.stringify({ new_owner_email: newOwnerEmail }),
  })) as Workspace;
  clearWorkspacesCache();
  return ws;
}

export async function leaveWorkspace(id: string): Promise<string> {
  const data = (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/leave`, {
    method: 'POST',
  })) as { detail?: string };
  clearWorkspacesCache();
  return String(data.detail ?? 'You left the workspace.');
}

// --- Workspaces: members (§3.2) ---

export async function fetchWorkspaceMembers(id: string, includeRemoved = false): Promise<WorkspaceMember[]> {
  const qs = includeRemoved ? '?include_removed=true' : '';
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/members${qs}`);
  return ((data as { members: WorkspaceMember[] }).members ?? []);
}

export async function setWorkspaceMemberRole(id: string, email: string, role: 'admin' | 'editor' | 'viewer'): Promise<WorkspaceMember> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/members/${encodeURIComponent(email)}/role`, {
    method: 'PATCH',
    body: JSON.stringify({ role }),
  })) as WorkspaceMember;
}

export async function setWorkspaceMemberCap(id: string, email: string, capMinutes: number | null): Promise<WorkspaceMember> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/members/${encodeURIComponent(email)}/cap`, {
    method: 'PATCH',
    body: JSON.stringify({ cap_minutes: capMinutes }),
  })) as WorkspaceMember;
}

export async function setWorkspaceMemberPosting(id: string, email: string, canPostSocial: boolean): Promise<WorkspaceMember> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/members/${encodeURIComponent(email)}/posting`, {
    method: 'PATCH',
    body: JSON.stringify({ can_post_social: canPostSocial }),
  })) as WorkspaceMember;
}

export async function removeWorkspaceMember(id: string, email: string): Promise<string> {
  const data = (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/members/${encodeURIComponent(email)}`, {
    method: 'DELETE',
  })) as { detail?: string };
  return String(data.detail ?? 'Member removed.');
}

// --- Workspaces: invites (§3.3) ---

export async function createWorkspaceInvite(
  id: string,
  body: { email: string; role: 'admin' | 'editor' | 'viewer'; can_post_social?: boolean },
): Promise<{ invite: WorkspaceInvite; email_sent: boolean; smtp_configured: boolean }> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/invites`, {
    method: 'POST',
    body: JSON.stringify(body),
  })) as { invite: WorkspaceInvite; email_sent: boolean; smtp_configured: boolean };
}

export async function listWorkspaceInvites(id: string, status = 'pending'): Promise<WorkspaceInvite[]> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/invites?status=${encodeURIComponent(status)}`);
  return ((data as { invites: WorkspaceInvite[] }).invites ?? []);
}

export async function acceptWorkspaceInvite(token: string): Promise<{ workspace: Workspace; role: string }> {
  return (await authenticatedFetch('/api/workspaces/invites/accept', {
    method: 'POST',
    body: JSON.stringify({ token }),
  })) as { workspace: Workspace; role: string };
}

export async function revokeWorkspaceInvite(id: string, inviteId: string): Promise<string> {
  const data = (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/invites/${encodeURIComponent(inviteId)}/revoke`, {
    method: 'POST',
  })) as { detail?: string };
  return String(data.detail ?? 'Invite revoked.');
}

export async function resendWorkspaceInvite(
  id: string,
  inviteId: string,
): Promise<{ invite: WorkspaceInvite; email_sent: boolean }> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/invites/${encodeURIComponent(inviteId)}/resend`, {
    method: 'POST',
  })) as { invite: WorkspaceInvite; email_sent: boolean };
}

// --- Workspaces: minutes pool, caps, top-ups (§3.4) ---

export async function fetchWorkspaceUsage(id: string): Promise<WorkspaceUsage> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/usage`)) as WorkspaceUsage;
}

/** Same workspace usage shape via GET /api/usage?workspace_id= —
 *  the form the dashboard usage card uses, so it needs no new fetch. */
export async function fetchUsageForWorkspace(id: string): Promise<WorkspaceUsage> {
  return (await authenticatedFetch(`/api/usage?workspace_id=${encodeURIComponent(id)}`)) as WorkspaceUsage;
}

export async function createWorkspaceTopup(id: string, packId: string): Promise<unknown> {
  return authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/topup`, {
    method: 'POST',
    body: JSON.stringify({ pack_id: packId }),
  });
}

export async function fetchWorkspaceTopups(id: string): Promise<{ buckets: MinuteBucket[]; topup_minutes: number }> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(id)}/topups`)) as { buckets: MinuteBucket[]; topup_minutes: number };
}

// --- Workspaces: share links (§3.5) ---

export async function createShareLink(
  workspaceId: string,
  projectId: string,
  expiresInDays = 7,
): Promise<{ share_link: ShareLink; url: string }> {
  return (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/projects/${encodeURIComponent(projectId)}/share-links`, {
    method: 'POST',
    body: JSON.stringify({ expires_in_days: expiresInDays }),
  })) as { share_link: ShareLink; url: string };
}

export async function listShareLinks(workspaceId: string, projectId: string): Promise<ShareLink[]> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/projects/${encodeURIComponent(projectId)}/share-links`);
  return ((data as { share_links: ShareLink[] }).share_links ?? []);
}

export async function revokeShareLink(workspaceId: string, linkId: string): Promise<string> {
  const data = (await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/share-links/${encodeURIComponent(linkId)}/revoke`, {
    method: 'POST',
  })) as { detail?: string };
  return String(data.detail ?? 'Share link revoked.');
}

/** Public share view — NO auth. Unknown / expired / revoked tokens
 *  all answer the same 404, never saying which. */
export async function fetchPublicShare(token: string): Promise<PublicShareView> {
  const r = await fetch(`${API}/api/share/${encodeURIComponent(token)}`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(r.status === 404 ? 'This share link is not available. It may have expired or been revoked.' : String((data as { detail?: string }).detail ?? `Share link request failed (${r.status})`));
  return data as PublicShareView;
}

// --- Workspaces: workspace connections (§5.6 / §11.5) ---
// A workspace project publishes through the WORKSPACE's connected
// social accounts only — never the acting member's personal account.
// The account is connected on the workspace page (Owner/Admin
// only); any member may read the list, and tokens are never
// returned. YouTube/TikTok use the code-paste flow (open the
// consent URL, paste the code); Meta redirects back to the
// workspace page with ?code=...&state=..., and the state is bound
// to (member, workspace) so the code can only ever bind to this
// workspace.
export type WorkspaceConnection = {
  provider: string;
  label: string;
  status: 'connected' | 'not_connected' | 'needs_setup';
  account_id: string;
  account_name: string;
  connected_at: string | null;
  setup_note: string;
  shared_by?: string;
};

export async function listWorkspaceConnections(workspaceId: string): Promise<WorkspaceConnection[]> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/connections`);
  return ((data as { connections: WorkspaceConnection[] }).connections ?? []);
}

export async function workspaceConnectionAuthUrl(workspaceId: string, provider: string): Promise<{ auth_url: string; redirect_uri?: string; state?: string; provider: string }> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/connections/${encodeURIComponent(provider)}/auth-url`);
  return data as { auth_url: string; redirect_uri?: string; state?: string; provider: string };
}

export async function workspaceYoutubeExchange(workspaceId: string, code: string): Promise<{ connected: boolean; channel_title: string }> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/connections/youtube/exchange`, {
    method: 'POST',
    body: JSON.stringify({ code }),
  });
  return data as { connected: boolean; channel_title: string };
}

export async function workspaceTiktokExchange(workspaceId: string, code: string): Promise<{ connected: boolean; account_name: string }> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/connections/tiktok/exchange`, {
    method: 'POST',
    body: JSON.stringify({ code }),
  });
  return data as { connected: boolean; account_name: string };
}

export async function workspaceMetaExchange(workspaceId: string, code: string, provider: 'instagram' | 'facebook', redirectUri: string, state: string): Promise<{ provider: string; pages: MetaPage[]; message: string }> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/connections/meta/exchange`, {
    method: 'POST',
    body: JSON.stringify({ code, provider, redirect_uri: redirectUri, state }),
  });
  return data as { provider: string; pages: MetaPage[]; message: string };
}

export async function workspaceMetaSelectPage(workspaceId: string, pageId: string): Promise<{ connected: boolean; provider: string; account_name?: string; page_name?: string }> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/connections/meta/select-page`, {
    method: 'POST',
    body: JSON.stringify({ page_id: pageId }),
  });
  return data as { connected: boolean; provider: string; account_name?: string; page_name?: string };
}

export async function disconnectWorkspaceConnection(workspaceId: string, provider: string): Promise<void> {
  await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/connections/${encodeURIComponent(provider)}`, { method: 'DELETE' });
}

export async function workspaceTiktokCreatorInfo(workspaceId: string): Promise<{ creator_info: TikTokCreatorInfo; audit_status: string }> {
  const data = await authenticatedFetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/connections/tiktok/creator-info`);
  return data as { creator_info: TikTokCreatorInfo; audit_status: string };
}

// --- Admin: workspaces (§3.6 / §9) ---
// Cookie session (credentials: 'include'), same adminError pattern
// as every other admin call. No new auth mechanism.

export type AdminWorkspaceRow = {
  id: string; name: string; kind: 'personal' | 'team'; owner_email: string;
  status: 'active' | 'revoked' | 'deleted'; seats_used: number; seat_limit: number | null;
  member_count: number; project_count: number; created_at: string;
};

export type AdminWorkspaceDetail = {
  workspace: Workspace;
  members: WorkspaceMember[];
  invites: WorkspaceInvite[];
  project_count: number;
  usage: WorkspaceUsage | null;
};

export type WorkspaceAuditEvent = {
  ts: number; at: string; event: string; source: string;
  email: string | null; detail: string; workspace_id: string | null;
};

export type WorkspaceMigrationStatus = {
  migrated: boolean;
  already_migrated?: boolean;
  workspaces_created?: number;
  projects_moved?: number;
  users_seen?: number;
  demo_skipped?: boolean;
  migrated_at?: string;
  personal_workspace_by_email?: Record<string, string>;
  failures?: { email: string; error: string }[];
  rollback?: boolean;
  rolled_back_at?: string;
  workspaces_removed?: number;
  projects_restored?: number;
};

export async function adminListWorkspaces(
  opts: { limit?: number; offset?: number; search?: string; status?: string } = {},
): Promise<{ workspaces: AdminWorkspaceRow[]; total: number }> {
  const params = new URLSearchParams();
  if (opts.limit !== undefined) params.set('limit', String(opts.limit));
  if (opts.offset !== undefined) params.set('offset', String(opts.offset));
  if (opts.search) params.set('search', opts.search);
  if (opts.status) params.set('status', opts.status);
  const qs = params.toString();
  const r = await fetch(`${API}/api/admin/workspaces${qs ? `?${qs}` : ''}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Workspaces request failed (${r.status})`);
  return data as { workspaces: AdminWorkspaceRow[]; total: number };
}

export async function adminGetWorkspace(id: string): Promise<AdminWorkspaceDetail> {
  const r = await fetch(`${API}/api/admin/workspaces/${encodeURIComponent(id)}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Workspace request failed (${r.status})`);
  return data as AdminWorkspaceDetail;
}

export async function adminRevokeWorkspace(id: string, reason: string): Promise<Workspace> {
  const r = await fetch(`${API}/api/admin/workspaces/${encodeURIComponent(id)}/revoke`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ reason }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Revoke failed (${r.status})`);
  return data as Workspace;
}

export async function adminRestoreWorkspace(id: string, reason: string): Promise<Workspace> {
  const r = await fetch(`${API}/api/admin/workspaces/${encodeURIComponent(id)}/restore`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ reason }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Restore failed (${r.status})`);
  return data as Workspace;
}

export async function adminSetWorkspaceSeats(id: string, seatLimitOverride: number | null): Promise<Workspace> {
  const r = await fetch(`${API}/api/admin/workspaces/${encodeURIComponent(id)}/seats`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ seat_limit_override: seatLimitOverride }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Seat override failed (${r.status})`);
  return data as Workspace;
}

export async function adminGetWorkspaceAudit(id: string, limit = 100): Promise<WorkspaceAuditEvent[]> {
  const r = await fetch(`${API}/api/admin/workspaces/${encodeURIComponent(id)}/audit?limit=${limit}`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Workspace audit request failed (${r.status})`);
  return ((data as { events: WorkspaceAuditEvent[] }).events ?? []);
}

export async function adminGrantWorkspaceMinutes(
  id: string,
  body: { minutes: number; source?: string; expiry_days?: number; reason: string },
): Promise<unknown> {
  const r = await fetch(`${API}/api/admin/workspaces/${encodeURIComponent(id)}/grant-minutes`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Grant failed (${r.status})`);
  return data;
}

export async function adminMigrationStatus(): Promise<WorkspaceMigrationStatus> {
  const r = await fetch(`${API}/api/admin/workspaces/migration`, { credentials: 'include', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Migration status request failed (${r.status})`);
  return data as WorkspaceMigrationStatus;
}

export async function adminRunMigration(): Promise<WorkspaceMigrationStatus> {
  const r = await fetch(`${API}/api/admin/workspaces/migrate`, { method: 'POST', credentials: 'include' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Migration failed (${r.status})`);
  return data as WorkspaceMigrationStatus;
}

export async function adminRollbackMigration(): Promise<WorkspaceMigrationStatus & { blockers?: { workspace_id: string; reason: string }[] }> {
  const r = await fetch(`${API}/api/admin/workspaces/rollback`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
    body: JSON.stringify({ confirm: true }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw adminError(data, `Rollback failed (${r.status})`);
  return data as WorkspaceMigrationStatus & { blockers?: { workspace_id: string; reason: string }[] };
}

/* ------------------------------------------------------------------ */
/* Staff (roles build) — a separate auth world from /handrika.        */
/* Staff sign in through /staff only, with their own session token    */
/* (Bearer, stored in localStorage under 'shortsage-staff-token').     */
/* The server enforces every gate on each call; the UI only hides     */
/* buttons. A staff token is never accepted by /handrika routes.      */
/* ------------------------------------------------------------------ */

export const STAFF_TOKEN_KEY = 'shortsage-staff-token';

export function staffToken(): string | null {
  if (typeof window === 'undefined') return null;
  return window.localStorage.getItem(STAFF_TOKEN_KEY);
}

export function staffSaveToken(token: string): void {
  window.localStorage.setItem(STAFF_TOKEN_KEY, token);
}

export function staffClearToken(): void {
  window.localStorage.removeItem(STAFF_TOKEN_KEY);
}

export async function staffFetch(path: string, init: RequestInit = {}): Promise<unknown> {
  const token = staffToken();
  const headers: Record<string, string> = {
    ...(init.body && !(init.body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...((init.headers as Record<string, string> | undefined) ?? {}),
  };
  const r = await fetch(`${API}${path}`, { ...init, headers, cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) {
    staffClearToken();
    throw new ApiError(401, errorDetail(data, 'Your staff session expired. Sign in again.'));
  }
  if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Request failed (${r.status})`));
  return data;
}

export type StaffMember = {
  id: string; email: string; name: string; phone: string; role_id: string; role_name: string;
  team_ids: string[]; status: string; email_verified: boolean; phone_verified: boolean;
  kyc_status: string; shift: string | null; shift_times: { name: string; start: string; end: string; lunch_start: string | null; lunch_end: string | null };
  created_at: string; created_by: string; last_seen_at: string | null; fired_reason: string | null;
  fired_at: string | null; disabled_at: string | null; totp_enabled: boolean; online: boolean;
  gates?: { status: string; agreement_accepted: boolean; agreement_version: number; kyc_status: string; totp_enabled: boolean; email_verified: boolean; email_verification_required: boolean; email_blocked: boolean; phone_verified: boolean; phone_verification_required: boolean; phone_blocked: boolean; shift: string | null; online: boolean };
  permissions?: string[];
};

export type StaffRole = { id: string; name: string; description: string; permissions: string[]; builtin: boolean; created_at: string };

/** Every permission a staff role or team can grant. The server
 *  validates unknown permissions with a 422. */
export const STAFF_ALL_PERMISSIONS = [
  'users.view', 'users.unban', 'users.remove',
  'offers.view', 'offers.edit',
  'chat.view', 'chat.reply',
  'staff.view', 'staff.invite', 'staff.manage',
  'kyc.review', 'salary.view', 'salary.manage',
  'reports.view', 'attendance.view', 'leave.review',
];
export type StaffTeam = { id: string; name: string; description: string; lead_email: string | null; member_emails: string[]; permissions: string[]; created_at: string };
export type StaffInvite = { email: string; role_id: string; invite_link: string; expires_at: string };
export type StaffAgreement = { version: number; text: string; updated_at: string };
export type StaffKycRecord = { id: string; email: string; name: string; document_type: string; real_name: string; status: string; reviewer_notes: string | null; created_at: string; reviewed_at: string | null; reviewed_by: string | null };
export type StaffAttendance = { id: string; email: string; name: string; date: string; shift: string; check_in: string; check_out: string | null; minutes_worked: number | null; status: string };
export type StaffLeave = { id: string; email: string; name: string; leave_type: string; from_date: string; to_date: string; reason: string; status: string; reviewer_notes: string | null; created_at: string };
export type StaffReport = { id: string; email: string; name: string; kind: string; period: string; completed: string; pending: string; notes: string; status: string; review_comment: string | null; created_at: string };
export type StaffActivity = { id: string; email: string; action: string; detail: string; at: string };
export type StaffComplaint = { id: string; email: string; name: string; subject: string; message: string; status: string; resolution: string | null; replies: { by: string; role: string; text: string; at: string }[]; created_at: string };
export type StaffSalary = { id: string; email: string; name: string; month: string; amount: number; status: string; set_by: string; paid_date: string | null; created_at: string };
export type StaffSettings = { staff_email_verification_enabled: boolean; staff_phone_verification_enabled: boolean };

export async function staffLogin(email: string, password: string): Promise<{ totp_setup_required?: boolean; pending_token?: string; token?: string }> {
  return (await staffFetch('/api/staff/login', { method: 'POST', body: JSON.stringify({ email, password }) })) as { totp_setup_required?: boolean; pending_token?: string; token?: string };
}

export async function staffRegister(token: string, name: string, password: string, phone?: string): Promise<{ token: string; member: StaffMember }> {
  return (await staffFetch('/api/staff/register', { method: 'POST', body: JSON.stringify({ token, name, password, phone: phone || '' }) })) as { token: string; member: StaffMember };
}

export async function staffTotpSetup(pendingToken: string): Promise<{ secret: string; otpauth_url: string }> {
  return (await staffFetch('/api/staff/totp/setup', { method: 'POST', body: JSON.stringify({ pending_token: pendingToken }) })) as { secret: string; otpauth_url: string };
}

export async function staffTotpEnable(pendingToken: string, code: string): Promise<{ token: string; member: StaffMember }> {
  return (await staffFetch('/api/staff/totp/enable', { method: 'POST', body: JSON.stringify({ pending_token: pendingToken, code }) })) as { token: string; member: StaffMember };
}

export async function staffTotpLogin(pendingToken: string, code: string): Promise<{ token: string; member: StaffMember }> {
  return (await staffFetch('/api/staff/totp/login', { method: 'POST', body: JSON.stringify({ pending_token: pendingToken, code }) })) as { token: string; member: StaffMember };
}

export async function staffLogout(): Promise<void> {
  try { await staffFetch('/api/staff/logout', { method: 'POST' }); } catch { /* logout is best-effort */ }
  staffClearToken();
}

export async function staffMe(): Promise<{ member: StaffMember }> {
  return (await staffFetch('/api/staff/me')) as { member: StaffMember };
}

export async function staffPresence(): Promise<void> {
  await staffFetch('/api/staff/presence', { method: 'POST' });
}

export async function staffRequestUnbind(): Promise<{ detail: string }> {
  return (await staffFetch('/api/user/device/request-unbind', { method: 'POST', body: JSON.stringify({}) })) as { detail: string };
}

export async function staffGetAgreement(): Promise<{ agreement: StaffAgreement; accepted_version: number | null }> {
  return (await staffFetch('/api/staff/agreement')) as { agreement: StaffAgreement; accepted_version: number | null };
}

export async function staffAcceptAgreement(version: number): Promise<{ detail: string }> {
  return (await staffFetch('/api/staff/agreement/accept', { method: 'POST', body: JSON.stringify({ version }) })) as { detail: string };
}

export async function staffGetKyc(): Promise<{ record: StaffKycRecord | null }> {
  return (await staffFetch('/api/staff/kyc')) as { record: StaffKycRecord | null };
}

export async function staffSubmitKyc(form: FormData): Promise<{ record: StaffKycRecord; status: string }> {
  return (await staffFetch('/api/staff/kyc', { method: 'POST', body: form })) as { record: StaffKycRecord; status: string };
}

export async function staffVerifyEmailRequest(email: string): Promise<{ detail: string }> {
  return (await staffFetch('/api/staff/verify-email/request', { method: 'POST', body: JSON.stringify({ email }) })) as { detail: string };
}

export async function staffVerifyEmailConfirm(email: string, code: string): Promise<{ verified: boolean }> {
  return (await staffFetch('/api/staff/verify-email/confirm', { method: 'POST', body: JSON.stringify({ email, code }) })) as { verified: boolean };
}

export async function staffVerifyPhoneRequest(phone: string): Promise<{ detail: string }> {
  return (await staffFetch('/api/staff/verify-phone/request', { method: 'POST', body: JSON.stringify({ phone }) })) as { detail: string };
}

export async function staffVerifyPhoneConfirm(email: string, otp: string): Promise<{ verified: boolean }> {
  return (await staffFetch('/api/staff/verify-phone/confirm', { method: 'POST', body: JSON.stringify({ email, otp }) })) as { verified: boolean };
}

export async function staffListUsers(q?: string): Promise<{ users: { email: string; plan_slug: string; created_at: string; banned: boolean; suspended: boolean }[] }> {
  return (await staffFetch(`/api/staff/users${q ? `?q=${encodeURIComponent(q)}` : ''}`)) as { users: { email: string; plan_slug: string; created_at: string; banned: boolean; suspended: boolean }[] };
}

export async function staffUnbanUser(email: string): Promise<{ detail: string }> {
  return (await staffFetch(`/api/staff/users/${encodeURIComponent(email)}/unban`, { method: 'POST', body: JSON.stringify({}) })) as { detail: string };
}

export async function staffRemoveUser(email: string): Promise<{ detail: string }> {
  return (await staffFetch(`/api/staff/users/${encodeURIComponent(email)}`, { method: 'DELETE' })) as { detail: string };
}

export async function staffListOffers(): Promise<Offer[]> {
  return (await staffFetch('/api/staff/offers')) as Offer[];
}

export async function staffUpdateOffer(id: string, patch: Partial<Pick<Offer, 'name' | 'description' | 'enabled' | 'ends_at' | 'months_free' | 'percent'>>): Promise<Offer> {
  return (await staffFetch(`/api/staff/offers/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(patch) })) as Offer;
}

export async function staffCheckIn(): Promise<{ record: StaffAttendance }> {
  return (await staffFetch('/api/staff/attendance/check-in', { method: 'POST', body: JSON.stringify({}) })) as { record: StaffAttendance };
}

export async function staffCheckOut(): Promise<{ record: StaffAttendance }> {
  return (await staffFetch('/api/staff/attendance/check-out', { method: 'POST', body: JSON.stringify({}) })) as { record: StaffAttendance };
}

export async function staffMyAttendance(month?: string): Promise<{ records: StaffAttendance[] }> {
  return (await staffFetch(`/api/staff/attendance${month ? `?month=${month}` : ''}`)) as { records: StaffAttendance[] };
}

export async function staffRequestLeave(body: { from_date: string; to_date: string; reason: string; leave_type?: string }): Promise<{ leave: StaffLeave }> {
  return (await staffFetch('/api/staff/leave', { method: 'POST', body: JSON.stringify(body) })) as { leave: StaffLeave };
}

export async function staffMyLeave(): Promise<{ leave: StaffLeave[] }> {
  return (await staffFetch('/api/staff/leave')) as { leave: StaffLeave[] };
}

export async function staffSubmitReport(body: { kind: string; period: string; completed: string[]; pending?: string[]; notes?: string }): Promise<{ report: StaffReport }> {
  return (await staffFetch('/api/staff/reports', { method: 'POST', body: JSON.stringify(body) })) as { report: StaffReport };
}

export async function staffMyReports(): Promise<{ reports: StaffReport[] }> {
  return (await staffFetch('/api/staff/reports')) as { reports: StaffReport[] };
}

export async function staffCreateComplaint(body: { subject: string; message: string }): Promise<{ complaint: StaffComplaint }> {
  return (await staffFetch('/api/staff/complaints', { method: 'POST', body: JSON.stringify(body) })) as { complaint: StaffComplaint };
}

export async function staffMyComplaints(): Promise<{ complaints: StaffComplaint[] }> {
  return (await staffFetch('/api/staff/complaints')) as { complaints: StaffComplaint[] };
}

export async function staffReplyComplaint(id: string, message: string): Promise<{ complaint: StaffComplaint }> {
  return (await staffFetch(`/api/staff/complaints/${encodeURIComponent(id)}/reply`, { method: 'POST', body: JSON.stringify({ message }) })) as { complaint: StaffComplaint };
}

export async function staffMySalary(): Promise<{ salaries: StaffSalary[] }> {
  return (await staffFetch('/api/staff/salary')) as { salaries: StaffSalary[] };
}

export async function staffPayslip(id: string): Promise<{ payslip: { name: string; email: string; month: string; amount: number; status: string; paid_date: string | null } }> {
  return (await staffFetch(`/api/staff/salary/${encodeURIComponent(id)}/payslip`)) as { payslip: { name: string; email: string; month: string; amount: number; status: string; paid_date: string | null } };
}

export async function staffMyTeam(): Promise<{ team: StaffTeam | null; members: StaffMember[]; reports: StaffReport[]; attendance_today: StaffAttendance[] }> {
  return (await staffFetch('/api/staff/team')) as { team: StaffTeam | null; members: StaffMember[]; reports: StaffReport[]; attendance_today: StaffAttendance[] };
}

export async function staffChatList(): Promise<{ conversations: ChatConversation[] }> {
  return (await staffFetch('/api/staff/chat/conversations')) as { conversations: ChatConversation[] };
}

export async function staffChatAssign(id: string): Promise<{ conversation: ChatConversation }> {
  return (await staffFetch(`/api/staff/chat/${encodeURIComponent(id)}/assign`, { method: 'POST', body: JSON.stringify({}) })) as { conversation: ChatConversation };
}

export async function staffChatReply(id: string, text: string): Promise<{ message: ChatMessage }> {
  return (await staffFetch(`/api/staff/chat/${encodeURIComponent(id)}/reply`, { method: 'POST', body: JSON.stringify({ text }) })) as { message: ChatMessage };
}

export async function staffChatMessages(id: string, since?: string): Promise<{ messages: ChatMessage[] }> {
  return (await staffFetch(`/api/staff/chat/${encodeURIComponent(id)}/messages${since ? `?since=${encodeURIComponent(since)}` : ''}`)) as { messages: ChatMessage[] };
}

/* --- admin staff management (Super Admin only, /handrika) --- */

async function adminStaffFetch(path: string, init: RequestInit = {}): Promise<unknown> {
  // Slow mobile data drops single requests ("Failed to fetch") — retry
  // a network failure up to 2 more times with ~1s backoff. HTTP errors
  // (4xx/5xx) are server answers, never retried — they surface at once.
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const r = await fetch(`${API}${path}`, {
        ...init, credentials: 'include', cache: 'no-store',
        headers: { ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...((init.headers as Record<string, string> | undefined) ?? {}) },
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(String((data as { detail?: string }).detail ?? `Request failed (${r.status})`));
      return data;
    } catch (e) {
      const isNetworkError = e instanceof TypeError
        || (e instanceof Error && /failed to fetch|network ?request failed|networkerror/i.test(e.message));
      if (!isNetworkError || attempt === 2) throw e;
      await sleep(1000 * (attempt + 1));
    }
  }
  throw new Error('Request failed.');
}

export async function adminStaffMembers(): Promise<{ members: StaffMember[] }> {
  return (await adminStaffFetch('/api/admin/staff/members')) as { members: StaffMember[] };
}

export async function adminStaffInvite(email: string, roleId: string): Promise<StaffInvite> {
  return (await adminStaffFetch('/api/admin/staff/invites', { method: 'POST', body: JSON.stringify({ email, role_id: roleId }) })) as StaffInvite;
}

export async function adminStaffResendInvite(email: string): Promise<StaffInvite> {
  return (await adminStaffFetch(`/api/admin/staff/invites/${encodeURIComponent(email)}/resend`, { method: 'POST', body: JSON.stringify({}) })) as StaffInvite;
}

export async function adminStaffRevokeInvite(email: string): Promise<{ detail: string }> {
  return (await adminStaffFetch(`/api/admin/staff/invites/${encodeURIComponent(email)}`, { method: 'DELETE' })) as { detail: string };
}

export async function adminStaffSetRole(email: string, roleId: string): Promise<{ member: StaffMember }> {
  return (await adminStaffFetch(`/api/admin/staff/members/${encodeURIComponent(email)}/role`, { method: 'POST', body: JSON.stringify({ role_id: roleId }) })) as { member: StaffMember };
}

export async function adminStaffSetShift(email: string, shift: string): Promise<{ member: StaffMember }> {
  return (await adminStaffFetch(`/api/admin/staff/members/${encodeURIComponent(email)}/shift`, { method: 'POST', body: JSON.stringify({ shift }) })) as { member: StaffMember };
}

export async function adminStaffDisable(email: string): Promise<{ member: StaffMember }> {
  return (await adminStaffFetch(`/api/admin/staff/members/${encodeURIComponent(email)}/disable`, { method: 'POST', body: JSON.stringify({}) })) as { member: StaffMember };
}

export async function adminStaffEnable(email: string): Promise<{ member: StaffMember }> {
  return (await adminStaffFetch(`/api/admin/staff/members/${encodeURIComponent(email)}/enable`, { method: 'POST', body: JSON.stringify({}) })) as { member: StaffMember };
}

export async function adminStaffFire(email: string, reason: string): Promise<{ member: StaffMember }> {
  return (await adminStaffFetch(`/api/admin/staff/members/${encodeURIComponent(email)}/fire`, { method: 'POST', body: JSON.stringify({ reason }) })) as { member: StaffMember };
}

export async function adminStaffRehire(email: string): Promise<{ member: StaffMember }> {
  return (await adminStaffFetch(`/api/admin/staff/members/${encodeURIComponent(email)}/rehire`, { method: 'POST', body: JSON.stringify({}) })) as { member: StaffMember };
}

export async function adminStaffResetTotp(email: string): Promise<{ detail: string }> {
  return (await adminStaffFetch(`/api/admin/staff/members/${encodeURIComponent(email)}/totp/reset`, { method: 'POST', body: JSON.stringify({}) })) as { detail: string };
}

export async function adminStaffRoles(): Promise<{ roles: StaffRole[] }> {
  return (await adminStaffFetch('/api/admin/staff/roles')) as { roles: StaffRole[] };
}

export async function adminStaffCreateRole(body: { id: string; name: string; description?: string; permissions: string[] }): Promise<{ role: StaffRole }> {
  return (await adminStaffFetch('/api/admin/staff/roles', { method: 'POST', body: JSON.stringify(body) })) as { role: StaffRole };
}

export async function adminStaffUpdateRole(id: string, body: { name?: string; description?: string; permissions?: string[] }): Promise<{ role: StaffRole }> {
  return (await adminStaffFetch(`/api/admin/staff/roles/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) })) as { role: StaffRole };
}

export async function adminStaffDeleteRole(id: string): Promise<{ detail: string }> {
  return (await adminStaffFetch(`/api/admin/staff/roles/${encodeURIComponent(id)}`, { method: 'DELETE' })) as { detail: string };
}

export async function adminStaffTeams(): Promise<{ teams: StaffTeam[] }> {
  return (await adminStaffFetch('/api/admin/staff/teams')) as { teams: StaffTeam[] };
}

export async function adminStaffCreateTeam(body: { id: string; name: string; description?: string; lead_email?: string | null; permissions?: string[] }): Promise<{ team: StaffTeam }> {
  return (await adminStaffFetch('/api/admin/staff/teams', { method: 'POST', body: JSON.stringify(body) })) as { team: StaffTeam };
}

export async function adminStaffUpdateTeam(id: string, body: { name?: string; description?: string; lead_email?: string | null; permissions?: string[] }): Promise<{ team: StaffTeam }> {
  return (await adminStaffFetch(`/api/admin/staff/teams/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) })) as { team: StaffTeam };
}

export async function adminStaffDeleteTeam(id: string): Promise<{ detail: string }> {
  return (await adminStaffFetch(`/api/admin/staff/teams/${encodeURIComponent(id)}`, { method: 'DELETE' })) as { detail: string };
}

export async function adminStaffAddTeamMember(id: string, email: string): Promise<{ team: StaffTeam }> {
  return (await adminStaffFetch(`/api/admin/staff/teams/${encodeURIComponent(id)}/members`, { method: 'POST', body: JSON.stringify({ email }) })) as { team: StaffTeam };
}

export async function adminStaffRemoveTeamMember(id: string, email: string): Promise<{ team: StaffTeam }> {
  return (await adminStaffFetch(`/api/admin/staff/teams/${encodeURIComponent(id)}/members/${encodeURIComponent(email)}`, { method: 'DELETE' })) as { team: StaffTeam };
}

export async function adminStaffSettings(): Promise<{ settings: StaffSettings }> {
  return (await adminStaffFetch('/api/admin/staff/settings')) as { settings: StaffSettings };
}

export async function adminStaffUpdateSettings(patch: Partial<StaffSettings>): Promise<{ settings: StaffSettings }> {
  return (await adminStaffFetch('/api/admin/staff/settings', { method: 'PATCH', body: JSON.stringify(patch) })) as { settings: StaffSettings };
}

export async function adminStaffAgreement(): Promise<{ agreement: StaffAgreement; acceptances: { email: string; version: number; accepted_at: string }[] }> {
  return (await adminStaffFetch('/api/admin/staff/agreement')) as { agreement: StaffAgreement; acceptances: { email: string; version: number; accepted_at: string }[] };
}

export async function adminStaffUpdateAgreement(text: string): Promise<{ agreement: StaffAgreement }> {
  return (await adminStaffFetch('/api/admin/staff/agreement', { method: 'PUT', body: JSON.stringify({ text }) })) as { agreement: StaffAgreement };
}

export async function adminStaffKyc(status?: string): Promise<{ records: StaffKycRecord[] }> {
  return (await adminStaffFetch(`/api/admin/staff/kyc${status ? `?status=${status}` : ''}`)) as { records: StaffKycRecord[] };
}

export async function adminStaffKycReview(id: string, approve: boolean, reason?: string): Promise<{ record: StaffKycRecord }> {
  return (await adminStaffFetch(`/api/admin/staff/kyc/${encodeURIComponent(id)}/review`, { method: 'POST', body: JSON.stringify({ approve, reason: reason || '' }) })) as { record: StaffKycRecord };
}

export function adminStaffKycDocumentUrl(id: string, kind: string): string {
  return `${API}/api/admin/staff/kyc/${encodeURIComponent(id)}/document/${encodeURIComponent(kind)}`;
}

export async function adminStaffAttendanceDaily(date?: string): Promise<{ date: string; records: StaffAttendance[]; absent: { email: string; name: string; shift: string; status: string }[] }> {
  return (await adminStaffFetch(`/api/admin/staff/attendance${date ? `?date=${date}` : ''}`)) as { date: string; records: StaffAttendance[]; absent: { email: string; name: string; shift: string; status: string }[] };
}

export async function adminStaffAttendanceMonthly(email: string, month: string): Promise<{ email: string; month: string; counts: Record<string, number>; days_recorded: number; minutes_worked: number; records: StaffAttendance[] }> {
  return (await adminStaffFetch(`/api/admin/staff/attendance/monthly?email=${encodeURIComponent(email)}&month=${month}`)) as { email: string; month: string; counts: Record<string, number>; days_recorded: number; minutes_worked: number; records: StaffAttendance[] };
}

export async function adminStaffPresence(): Promise<{ members: StaffMember[] }> {
  return (await adminStaffFetch('/api/admin/staff/presence')) as { members: StaffMember[] };
}

export async function adminStaffLeave(status?: string): Promise<{ leaves: StaffLeave[] }> {
  return (await adminStaffFetch(`/api/admin/staff/leave${status ? `?status=${status}` : ''}`)) as { leaves: StaffLeave[] };
}

export async function adminStaffLeaveCurrent(): Promise<{ on_leave: StaffLeave[] }> {
  return (await adminStaffFetch('/api/admin/staff/leave/current')) as { on_leave: StaffLeave[] };
}

export async function adminStaffLeaveReview(id: string, approve: boolean, notes?: string): Promise<{ leave: StaffLeave }> {
  return (await adminStaffFetch(`/api/admin/staff/leave/${encodeURIComponent(id)}/review`, { method: 'POST', body: JSON.stringify({ approve, reviewer_notes: notes || '' }) })) as { leave: StaffLeave };
}

export async function adminStaffReports(status?: string): Promise<{ reports: StaffReport[] }> {
  return (await adminStaffFetch(`/api/admin/staff/reports${status ? `?status=${status}` : ''}`)) as { reports: StaffReport[] };
}

export async function adminStaffReportReview(id: string, notes: string): Promise<{ report: StaffReport }> {
  return (await adminStaffFetch(`/api/admin/staff/reports/${encodeURIComponent(id)}/review`, { method: 'POST', body: JSON.stringify({ reviewer_notes: notes }) })) as { report: StaffReport };
}

export async function adminStaffActivities(email?: string): Promise<{ activities: StaffActivity[] }> {
  return (await adminStaffFetch(`/api/admin/staff/activities${email ? `?email=${encodeURIComponent(email)}` : ''}`)) as { activities: StaffActivity[] };
}

export async function adminStaffComplaints(status?: string): Promise<{ complaints: StaffComplaint[] }> {
  return (await adminStaffFetch(`/api/admin/staff/complaints${status ? `?status=${status}` : ''}`)) as { complaints: StaffComplaint[] };
}

export async function adminStaffComplaintReply(id: string, message: string): Promise<{ complaint: StaffComplaint }> {
  return (await adminStaffFetch(`/api/admin/staff/complaints/${encodeURIComponent(id)}/reply`, { method: 'POST', body: JSON.stringify({ message }) })) as { complaint: StaffComplaint };
}

export async function adminStaffComplaintResolve(id: string, resolution: string): Promise<{ complaint: StaffComplaint }> {
  return (await adminStaffFetch(`/api/admin/staff/complaints/${encodeURIComponent(id)}/resolve`, { method: 'POST', body: JSON.stringify({ resolution }) })) as { complaint: StaffComplaint };
}

export async function adminStaffSalaries(email?: string, month?: string): Promise<{ salaries: StaffSalary[] }> {
  const q = new URLSearchParams();
  if (email) q.set('email', email);
  if (month) q.set('month', month);
  const s = q.toString();
  return (await adminStaffFetch(`/api/admin/staff/salary${s ? `?${s}` : ''}`)) as { salaries: StaffSalary[] };
}

export async function adminStaffSetSalary(email: string, month: string, amount: number): Promise<{ salary: StaffSalary }> {
  return (await adminStaffFetch('/api/admin/staff/salary', { method: 'POST', body: JSON.stringify({ email, month, amount }) })) as { salary: StaffSalary };
}

export async function adminStaffMarkSalaryPaid(id: string, paidDate: string): Promise<{ salary: StaffSalary }> {
  return (await adminStaffFetch(`/api/admin/staff/salary/${encodeURIComponent(id)}/mark-paid`, { method: 'POST', body: JSON.stringify({ paid_date: paidDate }) })) as { salary: StaffSalary };
}

/* --- live chat (public widget + staff/admin inbox) --- */

export type ChatMessage = { id: string; conversation_id: string; sender: string; sender_email: string | null; text: string; created_at: string };
export type ChatConversation = { id: string; visitor_key: string; name: string; status: string; assigned_to: string | null; created_at: string; last_message_at: string; unread_staff: number; unread_visitor: number };

export async function chatStatus(): Promise<{ enabled: boolean; agents_online: number }> {
  const r = await fetch(`${API}/api/chat/status`, { cache: 'no-store' });
  return (await r.json().catch(() => ({ enabled: false, agents_online: 0 }))) as { enabled: boolean; agents_online: number };
}

export async function chatCreate(visitorKey: string, name: string): Promise<{ conversation: ChatConversation }> {
  const r = await fetch(`${API}/api/chat/conversations`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ visitor_key: visitorKey, name }) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Could not start the chat (${r.status})`));
  return data as { conversation: ChatConversation };
}

export async function chatMessages(id: string, visitorKey: string, since?: string): Promise<{ messages: ChatMessage[] }> {
  const r = await fetch(`${API}/api/chat/${encodeURIComponent(id)}/messages?visitor_key=${encodeURIComponent(visitorKey)}${since ? `&since=${encodeURIComponent(since)}` : ''}`, { cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Could not load messages (${r.status})`));
  return data as { messages: ChatMessage[] };
}

export async function chatPost(id: string, visitorKey: string, text: string): Promise<{ message: ChatMessage }> {
  const r = await fetch(`${API}/api/chat/${encodeURIComponent(id)}/messages`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ visitor_key: visitorKey, text }) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(r.status, errorDetail(data, `Could not send (${r.status})`));
  return data as { message: ChatMessage };
}

export async function adminChatSettings(): Promise<{ enabled: boolean }> {
  return (await adminStaffFetch('/api/admin/staff/chat/settings')) as { enabled: boolean };
}

export async function adminChatUpdateSettings(enabled: boolean): Promise<{ enabled: boolean }> {
  return (await adminStaffFetch('/api/admin/staff/chat/settings', { method: 'PATCH', body: JSON.stringify({ enabled }) })) as { enabled: boolean };
}

export async function adminChatList(): Promise<{ conversations: ChatConversation[] }> {
  return (await adminStaffFetch('/api/admin/support-chat/conversations')) as { conversations: ChatConversation[] };
}

export async function adminChatMessages(id: string, since?: string): Promise<{ messages: ChatMessage[] }> {
  return (await adminStaffFetch(`/api/admin/support-chat/${encodeURIComponent(id)}/messages${since ? `?since=${encodeURIComponent(since)}` : ''}`)) as { messages: ChatMessage[] };
}

export async function adminChatReply(id: string, text: string): Promise<{ message: ChatMessage }> {
  return (await adminStaffFetch(`/api/admin/support-chat/${encodeURIComponent(id)}/reply`, { method: 'POST', body: JSON.stringify({ text }) })) as { message: ChatMessage };
}

export async function adminChatClose(id: string): Promise<{ conversation: ChatConversation }> {
  return (await adminStaffFetch(`/api/admin/support-chat/${encodeURIComponent(id)}/close`, { method: 'POST', body: JSON.stringify({}) })) as { conversation: ChatConversation };
}
