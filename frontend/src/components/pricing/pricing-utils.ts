import type { Plan } from '@/lib/api';

export type Currency = 'INR' | 'USD';
export type Billing = 'monthly' | 'yearly';

/** A count of 1,000,000 in the plan store means "no cap" (Business
 *  weekly minutes). Never show the raw number to a user. */
export const UNLIMITED = 1000000;

export function formatMoney(amount: number, currency: Currency): string {
  const symbol = currency === 'INR' ? '₹' : '$';
  const locale = currency === 'INR' ? 'en-IN' : 'en-US';
  const decimals = Number.isInteger(amount) ? 0 : 2;
  return `${symbol}${amount.toLocaleString(locale, { minimumFractionDigits: decimals, maximumFractionDigits: 2 })}`;
}

/** Minor units (paise / cents) to major units (₹ / $). */
export function minorToMajor(minor: number | null | undefined): number {
  return (minor ?? 0) / 100;
}

/** The plan's monthly price in MINOR units for a currency. The
 *  public endpoint nulls the non-resolved currency, so this is null
 *  when the plan has no price in that currency. */
export function monthlyMinor(plan: Plan, currency: Currency): number | null {
  return currency === 'INR' ? plan.price_monthly_inr_paise : plan.price_monthly_usd_cents;
}

/** The plan's monthly price in MAJOR units (₹ / $) for a currency. */
export function monthlyMajor(plan: Plan, currency: Currency): number {
  return minorToMajor(monthlyMinor(plan, currency));
}

/** True when the plan costs nothing in either currency (the Free
 *  plan). The non-resolved currency is nulled by the public
 *  endpoint, so null counts as 0 here. */
export function isFreePlan(plan: Plan): boolean {
  return (plan.price_monthly_inr_paise ?? 0) === 0 && (plan.price_monthly_usd_cents ?? 0) === 0;
}

/** The price a card shows, from the server plan only. Yearly shows
 *  the per-month equivalent big and the yearly total small. A
 *  "contact" plan has no price: it shows "Custom pricing" and the
 *  billing toggle never affects it. Prices are stored in minor units
 *  and converted here for display only. */
export type DisplayPrice = { big: string; bigSuffix: string; small: string | null };
export function planDisplayPrice(plan: Plan, billing: Billing, currency: Currency): DisplayPrice {
  if (plan.pricing_mode === 'contact') return { big: 'Custom pricing', bigSuffix: '', small: null };
  // A contact plan's prices are nulled in the public API; a fixed
  // plan always carries numbers. The null guard below is defensive
  // (a fixed plan with no price is shown as custom, never crashed).
  const monthly = monthlyMinor(plan, currency);
  if (monthly === null) return { big: 'Custom pricing', bigSuffix: '', small: null };
  if (monthly === 0) return { big: 'Free', bigSuffix: '', small: 'Free forever' };
  if (billing === 'yearly' && plan.yearly_enabled) {
    const perMonth = currency === 'INR' ? plan.price_yearly_monthly_equiv_inr_paise : plan.price_yearly_monthly_equiv_usd_cents;
    const total = currency === 'INR' ? plan.price_yearly_total_inr_paise : plan.price_yearly_total_usd_cents;
    if (perMonth === null || total === null) return { big: formatMoney(monthly / 100, currency), bigSuffix: '/mo', small: 'Billed monthly' };
    return {
      big: formatMoney(perMonth / 100, currency),
      bigSuffix: '/mo',
      small: `${formatMoney(total / 100, currency)} billed yearly`,
    };
  }
  return { big: formatMoney(monthly / 100, currency), bigSuffix: '/mo', small: 'Billed monthly' };
}

/** The total the order summary / sticky bar shows before an order
 *  exists — always a server plan price, never a client computation.
 *  Monthly: the monthly price. Yearly: the full-year total.
 *  A "contact" plan has no price: 0 (never shown — it goes to the
 *  contact form, never to checkout). Returned in major units.
 *  saleTotalMinor, when given, is the server-computed flash-sale
 *  total for this plan + billing + currency (the checkout charges
 *  the same server price, so the summary must show it too). */
export function planTotal(plan: Plan, billing: Billing, currency: Currency, saleTotalMinor?: number | null): number {
  if (plan.pricing_mode === 'contact') return 0;
  if (saleTotalMinor !== null && saleTotalMinor !== undefined) return saleTotalMinor / 100;
  if (billing === 'yearly' && plan.yearly_enabled) {
    const total = currency === 'INR' ? plan.price_yearly_total_inr_paise : plan.price_yearly_total_usd_cents;
    return (total ?? 0) / 100;
  }
  return (monthlyMinor(plan, currency) ?? 0) / 100;
}

/** The "Save X%" badge for the SHOWN currency, from the server:
 *  save_pct_inr / save_pct_usd are calculated on the server from
 *  the real prices ((monthly - yearly_equiv) / monthly, rounded).
 *  Studio Pro: 20% in INR, 17% in USD. 0 means no plan offers a
 *  yearly discount in this currency — hide the badge. */
export function maxYearlyDiscount(plans: Plan[], currency: Currency): number {
  return plans.reduce((m, p) => {
    const pct = currency === 'INR' ? p.save_pct_inr : p.save_pct_usd;
    return Math.max(m, pct ?? 0);
  }, 0);
}

/** Is yearly billing "pay for 10 months, get 12" in the SHOWN
 *  currency? Derived from the server's per-currency discount, never
 *  hardcoded: the effective months paid for a year is
 *  12 x (1 - discount/100). With the standard 16.6667% discount
 *  that is 10.0 (9.999996 — the stored discount is 100/6 to 4
 *  decimals). The tolerance is tight on purpose: a 20% discount
 *  pays 9.6 months, which is NOT "pay for 10, get 12", so the
 *  tagline must stay hidden for it — that was the bug. */
export function yearlyIsPay10Get12(plans: Plan[], currency: Currency): boolean {
  const discount = plans
    .filter((p) => p.yearly_enabled)
    .reduce((m, p) => Math.max(m, currency === 'INR'
      ? (p.yearly_discount_pct_inr ?? 0)
      : (p.yearly_discount_pct_usd ?? 0)), 0);
  if (discount <= 0) return false;
  return Math.abs(12 * (1 - discount / 100) - 10) < 0.005;
}

/** "Best for" line. The server has no tagline field, so this is
 *  derived honestly from the plan's own fields (price, minutes,
 *  seats) — no invented limits, just a plain-language summary of
 *  what the plan is for. A "contact" plan is for agencies, teams
 *  and high-volume creators. */
export function planTagline(plan: Plan): string {
  if (plan.pricing_mode === 'contact') return 'For agencies, teams and high-volume creators.';
  if (isFreePlan(plan)) return 'Start free — make your first Shorts';
  if (plan.seats === null) return 'For teams and agencies';
  if (plan.seats > 1) return 'For teams and agencies';
  if ((plan.weekly_minutes ?? 0) >= 200) return 'For serious creators posting several times a week';
  return 'For creators posting every week';
}

/** "Most popular" comes from the server plan flag (admin-set on the
 *  plans page; at most one plan carries it). */
export function isMostPopular(plan: Plan): boolean {
  return plan.is_popular === true;
}

/** Caption languages a plan can use: ALL plans include ALL
 *  languages (user decision 2026-11-25) — no plan-based language
 *  gate. Translation (translating captions into another language)
 *  is still a separate per-plan feature and is not covered here. */
export function captionLine(_plan: Plan): string {
  return 'Captions in every language';
}

/** Does the plan's admin-editable features list mention one of the
 *  given phrases (case-insensitive)? Used for the compare table —
 *  a feature shows as available only when the plan's own config
 *  says so. */
export function planHasFeature(plan: Plan, ...needles: string[]): boolean {
  const text = (plan.features ?? []).join(' ').toLowerCase();
  return needles.some((n) => text.includes(n.toLowerCase()));
}

/** Max export quality as ANY plan display shows it — the one source
 *  of truth for displayed quality. The plan's `max_export_height`
 *  is the DISPLAY height (720 or 1080): no customer-facing display
 *  ever prints a label above 1080p, and the literal "4K" never
 *  appears. The plan's real render cap (`quality`) can be higher
 *  (2160x3840 = 4K in the backend), but the display value never
 *  caps rendering. The card checklist and the compare table both
 *  use this; the backend render cap is untouched. */
export function displayQuality(plan: Plan): string {
  if (typeof plan.max_export_height === 'number') {
    return plan.max_export_height <= 720 ? '720p' : '1080p';
  }
  // Fallback for a plan record without the display field (old data):
  // the short side of the quality string, capped at 1080p.
  const [, h] = (plan.quality || '').split('x').map((n) => parseInt(n, 10));
  if (!h || h <= 1280) return '720p';
  return '1080p';
}

/** The weekly minute line a plan card shows, from the plan
 *  record itself — never hardcoded. A "contact" plan has custom
 *  limits. Limits are weekly-only: one line, "X processing
 *  minutes / week". A fixed plan without a weekly figure shows no
 *  minutes line rather than an invented number. */
export function weeklyMinutesLine(plan: Plan): string[] {
  if (plan.pricing_mode === 'contact') return ['Custom processing minutes per week'];
  if (plan.weekly_minutes == null) return [];
  return [
    `${plan.weekly_minutes.toLocaleString('en-IN')} processing minutes / week`,
  ];
}

/** The card checklist — at most 7 lines, no duplicates. The plan's
 *  `features` array is deliberately NOT rendered: it repeats the
 *  minutes/clips lines already shown here. A "contact" plan shows
 *  the custom list (custom limits, priority queue, priority support)
 *  instead of numbers. Clip counts are NEVER shown here — the
 *  per-project clip cap is hidden, and there is no clips-per-month
 *  limit to show. */
export function planChecklist(plan: Plan): string[] {
  if (plan.pricing_mode === 'contact') {
    return [
      'Custom processing minutes',
      'Longer videos, higher limits',
      'Priority queue',
      'Captions in every language',
      'Custom retention',
      'Priority support',
    ];
  }
  // Weekly minutes from the plan record (weekly-only limits).
  const minutes = weeklyMinutesLine(plan);
  const length = `Videos up to ${plan.max_video_minutes} min long`;
  const quality = `${displayQuality(plan)} exports`;
  const watermark = plan.watermark ? 'ShortSage watermark on clips' : 'No watermark on clips';
  const storage = plan.retention_days === null
    ? `${plan.storage_gb} GB storage · kept permanently`
    : `${plan.storage_gb} GB storage · kept ${plan.retention_days} days`;
  return [...minutes, length, quality, watermark, storage, captionLine(plan)];
}
