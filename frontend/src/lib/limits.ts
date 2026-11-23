import type { ApiError } from './api';

/** Weekly usage limits + fair-use safety limits.
 *  Every number here comes from the server (GET /api/usage, plan
 *  data, or a job error's detail dict). Nothing in this file
 *  hardcodes a limit — the codes below are only the names the
 *  backend uses to say WHICH limit blocked an action. */

export type LimitAction = 'upgrade' | 'topup' | 'delete_clips' | 'wait' | null;

export type LimitDetail = {
  code: string;
  message: string;
  resets_at: string | null;
  action: LimitAction;
  /** Optional shortage, when the caller knows it (the upload form
   *  knows the video length and the minutes left): how many
   *  processing minutes the job needs and how many are available.
   *  The server's detail dict never carries these — they are only
   *  ever computed client-side from GET /api/usage + the file. */
  needed?: number;
  available?: number;
};

/** Codes the backend returns when a weekly minute limit
 *  blocks a job. VIDEO_EXCEEDS_WEEKLY_LIMIT means the video alone
 *  is longer than the whole weekly allowance (old data or an
 *  override lowered the limit) — waiting for the reset will not
 *  fix it, the message names the fix instead. There is no daily
 *  limit anymore (no DAILY_LIMIT / VIDEO_EXCEEDS_DAILY_LIMIT). */
export const MINUTE_LIMIT_CODES = new Set(['WEEKLY_LIMIT', 'VIDEO_TOO_LONG', 'VIDEO_EXCEEDS_WEEKLY_LIMIT', 'STORAGE_FULL']);

/** Codes the backend returns when a fair-use safety limit blocks
 *  an action. The numbers behind these limits are never shown to
 *  users — only the backend's friendly message. */
export const SAFETY_LIMIT_CODES = new Set([
  'PROJECT_CLIP_CAP',
  'DAILY_CLIP_CAP',
  'RERENDER_CAP',
  'RENDER_TIME_BUDGET',
  'CONCURRENT',
]);

export function isSafetyLimitCode(code: string | null | undefined): boolean {
  return !!code && SAFETY_LIMIT_CODES.has(code);
}

export function isMinuteLimitCode(code: string | null | undefined): boolean {
  return !!code && MINUTE_LIMIT_CODES.has(code);
}

/** Pull a structured limit error out of a thrown error. Job
 *  endpoints carry detail as a dict {code, message, resets_at,
 *  action}; older endpoints carry a plain string. Both are
 *  tolerated — a string becomes a message with no code. */
export function parseLimitDetail(err: unknown): LimitDetail | null {
  if (!err || typeof err !== 'object') return null;
  const raw = (err as ApiError).detailObj ?? (err as { detail?: unknown }).detail;
  if (raw && typeof raw === 'object') {
    const d = raw as Record<string, unknown>;
    const code = typeof d.code === 'string' ? d.code : '';
    const message = typeof d.message === 'string' ? d.message : '';
    if (!code && !message) return null;
    const needed = typeof d.needed === 'number' ? d.needed : undefined;
    const available = typeof d.available === 'number' ? d.available : undefined;
    return {
      code,
      message: message || 'This action was blocked by a limit.',
      resets_at: typeof d.resets_at === 'string' ? d.resets_at : null,
      action: (typeof d.action === 'string' ? d.action : null) as LimitAction,
      ...(needed !== undefined ? { needed } : {}),
      ...(available !== undefined ? { available } : {}),
    };
  }
  if (typeof raw === 'string' && raw) {
    return { code: '', message: raw, resets_at: null, action: null };
  }
  // Fall back to the error's own message (a plain-string detail
  // that was already flattened into ApiError.message).
  const msg = err instanceof Error ? err.message : '';
  if (!msg) return null;
  return { code: '', message: msg, resets_at: null, action: null };
}

/** "Resets in 5h 12m" — computed live from the server's resets_at.
 *  Returns '' when the reset time is missing or already past. */
export function formatResetsIn(resetsAt: string | null | undefined, nowMs = Date.now()): string {
  if (!resetsAt) return '';
  const ms = new Date(resetsAt).getTime() - nowMs;
  if (!Number.isFinite(ms) || ms <= 0) return '';
  const totalMin = Math.floor(ms / 60000);
  const days = Math.floor(totalMin / 1440);
  const hours = Math.floor((totalMin % 1440) / 60);
  const mins = totalMin % 60;
  if (days > 0) return `Resets in ${days}d ${hours}h`;
  if (hours > 0) return `Resets in ${hours}h ${mins}m`;
  if (mins > 0) return `Resets in ${mins}m`;
  return 'Resets in less than a minute';
}

/** "Resets at 12:00 AM" — the plain clock time of the reset. */
export function formatResetTime(resetsAt: string | null | undefined): string {
  if (!resetsAt) return '';
  const d = new Date(resetsAt);
  if (!Number.isFinite(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

/** Common timezones for the Settings selector. The suggested
 *  default is the browser's own timezone, not this list. */
export const COMMON_TIMEZONES: { value: string; label: string }[] = [
  { value: 'Asia/Kolkata', label: 'India — Asia/Kolkata (IST)' },
  { value: 'Asia/Dubai', label: 'UAE — Asia/Dubai (GST)' },
  { value: 'Asia/Singapore', label: 'Singapore — Asia/Singapore (SGT)' },
  { value: 'Asia/Dhaka', label: 'Bangladesh — Asia/Dhaka (BST)' },
  { value: 'Asia/Kathmandu', label: 'Nepal — Asia/Kathmandu (NPT)' },
  { value: 'Asia/Karachi', label: 'Pakistan — Asia/Karachi (PKT)' },
  { value: 'Asia/Colombo', label: 'Sri Lanka — Asia/Colombo' },
  { value: 'Asia/Bangkok', label: 'Thailand — Asia/Bangkok (ICT)' },
  { value: 'Asia/Jakarta', label: 'Indonesia — Asia/Jakarta (WIB)' },
  { value: 'Asia/Manila', label: 'Philippines — Asia/Manila (PHT)' },
  { value: 'Asia/Tokyo', label: 'Japan — Asia/Tokyo (JST)' },
  { value: 'Asia/Shanghai', label: 'China — Asia/Shanghai (CST)' },
  { value: 'Asia/Seoul', label: 'South Korea — Asia/Seoul (KST)' },
  { value: 'Australia/Sydney', label: 'Australia — Australia/Sydney (AEST)' },
  { value: 'Pacific/Auckland', label: 'New Zealand — Pacific/Auckland (NZST)' },
  { value: 'Europe/London', label: 'UK — Europe/London (GMT/BST)' },
  { value: 'Europe/Paris', label: 'Europe — Europe/Paris (CET)' },
  { value: 'Europe/Berlin', label: 'Europe — Europe/Berlin (CET)' },
  { value: 'Africa/Cairo', label: 'Egypt — Africa/Cairo (EET)' },
  { value: 'Africa/Lagos', label: 'Nigeria — Africa/Lagos (WAT)' },
  { value: 'America/New_York', label: 'US East — America/New_York (ET)' },
  { value: 'America/Chicago', label: 'US Central — America/Chicago (CT)' },
  { value: 'America/Denver', label: 'US Mountain — America/Denver (MT)' },
  { value: 'America/Los_Angeles', label: 'US West — America/Los_Angeles (PT)' },
  { value: 'America/Toronto', label: 'Canada East — America/Toronto (ET)' },
  { value: 'America/Sao_Paulo', label: 'Brazil — America/Sao_Paulo' },
  { value: 'UTC', label: 'UTC' },
];

/** The browser's own timezone, for the suggested default. */
export function browserTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Kolkata';
  } catch {
    return 'Asia/Kolkata';
  }
}
