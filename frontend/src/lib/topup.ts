import type { MinuteBucket } from './api';

/** Shared display helpers for Extra minutes (Task 3). Every number
 *  comes from the server — these helpers only label and format what
 *  the API already returned. No price, limit or expiry is hardcoded
 *  here: validity and expiry always come from the bucket / pack. */

/** Plain-language label for a bucket's backend `source`. Top-up,
 *  referral, promo and admin grants all live in ONE "Extra minutes"
 *  list — this label is the only thing that tells them apart. */
export function bucketSourceLabel(source: string): string {
  switch ((source || '').toLowerCase()) {
    case 'topup': return 'Top-up';
    case 'referral': return 'Referral bonus';
    case 'promo': return 'Promo';
    case 'admin_grant': return 'Bonus';
    case 'compensation': return 'Bonus';
    default: return 'Bonus';
  }
}

/** "Expires 23 May 2027" — the bucket's own expiry date, local time. */
export function formatBucketExpiry(expiresAt: string | null | undefined): string {
  if (!expiresAt) return 'No expiry shown';
  const d = new Date(expiresAt);
  if (!Number.isFinite(d.getTime())) return 'No expiry shown';
  return `Expires ${d.toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' })}`;
}

/** Whole minutes left in a bucket (the server may send fractions). */
export function bucketMinutesLeft(bucket: MinuteBucket): number {
  return Math.max(0, Math.floor(bucket.minutes_remaining));
}

/** Total minutes ever put into the user's live buckets. Used only
 *  for the low-balance check below — the meter itself shows the
 *  remaining total from GET /api/usage. */
export function bucketsTotal(buckets: MinuteBucket[]): number {
  return buckets.reduce((sum, b) => sum + Math.max(0, b.minutes_total), 0);
}

/** Low-balance warning: Extra minutes are under 20% of what was
 *  ever in the live buckets, or under 10 minutes remaining. Both
 *  thresholds come from the product rule, not the server — the
 *  minutes themselves always come from the API. */
export function isExtraMinutesLow(extraRemaining: number, buckets: MinuteBucket[]): boolean {
  if (extraRemaining <= 0) return false;
  if (extraRemaining < 10) return true;
  const total = bucketsTotal(buckets);
  if (total <= 0) return false;
  return extraRemaining / total < 0.2;
}

/** "Valid for 180 days" — a pack's validity, straight from the API. */
export function formatValidityDays(days: number): string {
  if (days <= 0) return '';
  if (days === 1) return 'Valid for 1 day';
  return `Valid for ${days} days`;
}
