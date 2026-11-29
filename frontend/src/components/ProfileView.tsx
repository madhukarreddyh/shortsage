import { useEffect, useState } from 'react';
import Link from 'next/link';
import UsageMeters from '@/components/UsageMeters';
import {
  COUNTRY_OPTIONS,
  type BillingMe,
  type Plan,
  type StorageUsage,
  type SubscriptionInfo,
  type UsageSummary,
  cancelBilling,
  changeBillingPlan,
  createTopup,
  fetchBillingMe,
  loadRazorpayCheckout,
  verifyTopup,
} from '@/lib/api';

/** The profile page's data, all from the server — nothing here is
 *  computed or invented by the frontend. Member-since is deliberately
 *  absent: /api/user/me returns only id/email/name, so there is no
 *  real join date to show and the row is omitted rather than faked. */
export type ProfileData = {
  me: { id: string; email: string; name: string | null };
  /** Weekly usage from GET /api/usage (weekly-only limits). The
   *  monthly credits balance is gone. */
  usage: UsageSummary;
  sub: SubscriptionInfo;
  storage: StorageUsage;
  plans: Plan[];
  currency: 'INR' | 'USD';
  country: string | null;
  billing: BillingMe | null;
};

/** A weekly limit of 1,000,000 in the plan store means "no cap"
 *  (Business weekly minutes) — never show the raw number. */
const UNLIMITED = 1000000;

function fmtNum(n: number): string {
  if (n % 1 === 0) return n.toLocaleString('en-US');
  return n.toFixed(2).replace(/\.?0+$/, '');
}

function formatMoney(amount: number, currency: 'INR' | 'USD'): string {
  const symbol = currency === 'INR' ? '₹' : '$';
  const locale = currency === 'INR' ? 'en-IN' : 'en-US';
  return `${symbol}${amount.toLocaleString(locale, { maximumFractionDigits: 2 })}`;
}

function fmtDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleDateString();
}

function Bar({ pct, over }: { pct: number; over?: boolean }) {
  const clamped = Math.max(0, Math.min(100, pct));
  const color = over ? 'bg-red-500' : clamped >= 80 ? 'bg-amber-500' : 'bg-[var(--ss-accent)]';
  return (
    <div className="mt-3 h-2 w-full overflow-hidden rounded-lg bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(clamped)} aria-valuemin={0} aria-valuemax={100}>
      <div className={`h-full ${color}`} style={{ width: `${clamped}%` }} />
    </div>
  );
}

function fmtBytes(bytes: number): string {
  const gb = bytes / 1_000_000_000;
  if (gb >= 1) return `${gb.toFixed(2)} GB`;
  const mb = bytes / 1_000_000;
  if (mb >= 1) return `${mb.toFixed(1)} MB`;
  return `${Math.round(bytes / 1000)} KB`;
}

/** Billing — the Razorpay subscription from the server
 *  (GET /api/billing/me), or an honest note when there is none.
 *  Razorpay charges on its own schedule; this section only shows
 *  state and lets the user cancel (at the cycle end), change plans
 *  (upgrade now / downgrade at the cycle end) or buy a top-up.
 *  Cancelling never cuts a paid period short: the plan stays active
 *  until the period ends, then moves to Free. */
function BillingSection({
  billing,
  sub,
  plans,
  isFree,
  currency,
}: {
  billing: BillingMe | null;
  sub: SubscriptionInfo;
  plans: Plan[];
  isFree: boolean;
  currency: 'INR' | 'USD';
}) {
  const [record, setRecord] = useState(billing);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [changePlan, setChangePlan] = useState('');
  const [changeBilling, setChangeBilling] = useState<'monthly' | 'yearly'>('monthly');
  const [topupMsg, setTopupMsg] = useState('');

  // Keep the section in sync when the page reloads its data.
  useEffect(() => { setRecord(billing); }, [billing]);

  if (record === null) {
    return (
      <section className="surface mt-6 p-5" aria-label="Billing">
        <h2 className="section-title">Billing</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Billing could not be loaded right now. Your plan itself is unaffected.
        </p>
      </section>
    );
  }

  const subscription = record.subscription;
  const nextBilling = subscription?.current_end
    ? new Date(subscription.current_end * 1000).toLocaleDateString()
    : null;
  const periodEnd = fmtDate(sub.period_end);

  async function cancel() {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      await cancelBilling();
      setMessage(
        `Automatic renewal is cancelled. Your plan stays active until ${periodEnd ?? 'the period ends'}, then moves to Free.`,
      );
      setConfirmCancel(false);
      const fresh = await fetchBillingMe();
      setRecord(fresh);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not cancel automatic renewal.');
    }
    setBusy(false);
  }

  async function change() {
    if (!changePlan) return;
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const res = await changeBillingPlan(changePlan, changeBilling);
      setMessage(
        res.applies === 'now'
          ? 'Your plan changed — the new plan applies now.'
          : 'Your plan will change at the end of the current period.',
      );
      const fresh = await fetchBillingMe();
      setRecord(fresh);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not change your plan.');
    }
    setBusy(false);
  }

  async function buyTopup() {
    setBusy(true);
    setTopupMsg('');
    setError('');
    try {
      const order = await createTopup('topup-60');
      const Razorpay = await loadRazorpayCheckout();
      if (!Razorpay) throw new Error('Razorpay Checkout could not be loaded. Please try again.');
      const rzp = new Razorpay({
        key: order.key_id,
        order_id: order.razorpay_order_id,
        amount: order.amount_minor,
        currency: order.currency,
        name: 'ShortSage',
        description: `Top-up: ${order.minutes} processing minutes (valid ${order.valid_days} days)`,
        handler: async (resp: { razorpay_payment_id: string; razorpay_order_id: string; razorpay_signature: string }) => {
          try {
            await verifyTopup(resp.razorpay_payment_id, resp.razorpay_order_id, resp.razorpay_signature);
            setTopupMsg('Payment received — your minutes are added once the payment is confirmed.');
            const fresh = await fetchBillingMe();
            setRecord(fresh);
          } catch (e) {
            setError(e instanceof Error ? e.message : 'Top-up verification failed.');
          }
        },
        modal: { ondismiss: () => setBusy(false) },
      });
      rzp.open();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start the top-up payment.');
      setBusy(false);
    }
  }

  const changeOptions = plans.filter((p) => p.pricing_mode === 'fixed' && p.slug !== sub.plan_slug);

  return (
    <section className="surface mt-6 p-5" aria-label="Billing">
      <h2 className="section-title">Billing</h2>
      {!record.razorpay_configured && (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Payments are opening soon — Razorpay is not configured yet.</p>
      )}
      {record.warnings.map((w) => (
        <p key={w} role="status" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">{w}</p>
      ))}
      {subscription ? (
        <dl className="mt-3 space-y-2 text-sm">
          <div className="flex flex-wrap justify-between gap-2">
            <dt className="text-[var(--ss-muted)]">Status</dt>
            <dd className="font-medium">
              {subscription.status === 'past_due'
                ? 'Payment failed — renewal is behind'
                : subscription.status === 'halted'
                  ? 'Halted — failed payments'
                  : subscription.status === 'cancelled' || subscription.status === 'completed'
                    ? 'Cancelled — active until the period ends'
                    : subscription.cancel_at_cycle_end
                      ? 'Auto-renew off — active until the period ends'
                      : 'Active — renews automatically'}
            </dd>
          </div>
          <div className="flex flex-wrap justify-between gap-2">
            <dt className="text-[var(--ss-muted)]">Renews through</dt>
            <dd className="font-medium">Razorpay</dd>
          </div>
          {nextBilling && (
            <div className="flex flex-wrap justify-between gap-2">
              <dt className="text-[var(--ss-muted)]">Next billing date</dt>
              <dd className="font-medium">{nextBilling}</dd>
            </div>
          )}
          {subscription.failures > 0 && (
            <div className="flex flex-wrap justify-between gap-2">
              <dt className="text-[var(--ss-muted)]">Failed payments</dt>
              <dd className="font-medium">{subscription.failures}</dd>
            </div>
          )}
        </dl>
      ) : (
        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          {isFree
            ? 'Automatic renewal is available on paid plans. Upgrade and your plan renews itself — you never have to pay manually again.'
            : 'No Razorpay subscription yet — subscribe from the Upgrade page and your plan renews itself.'}
        </p>
      )}

      {message && (
        <p role="status" className="mt-3 text-sm text-[var(--ss-muted)]">{message}</p>
      )}
      {error && (
        <p role="alert" className="mt-3 text-sm text-red-300">{error}</p>
      )}

      {subscription && !subscription.cancel_at_cycle_end && subscription.status !== 'cancelled' && (
        <div className="mt-4">
          {!confirmCancel ? (
            <button type="button" className="btn-ghost" disabled={busy} onClick={() => setConfirmCancel(true)}>
              Cancel automatic renewal
            </button>
          ) : (
            <div role="alert" className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
              <p>Cancel automatic renewal? Your plan stays active until {periodEnd ?? 'the period ends'}, then moves to Free.</p>
              <div className="mt-3 flex gap-2">
                <button type="button" className="btn-primary" disabled={busy} onClick={cancel}>Yes, cancel auto-renew</button>
                <button type="button" className="btn-ghost" onClick={() => setConfirmCancel(false)}>Keep my plan</button>
              </div>
            </div>
          )}
        </div>
      )}

      {subscription && changeOptions.length > 0 && (
        <div className="mt-4">
          <p className="field-label">Change plan</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <select className="input flex-1" value={changePlan} onChange={(e) => setChangePlan(e.target.value)} aria-label="New plan">
              <option value="">Choose a plan…</option>
              {changeOptions.map((p) => (
                <option key={p.slug} value={p.slug}>{p.name}</option>
              ))}
            </select>
            <select className="input" value={changeBilling} onChange={(e) => setChangeBilling(e.target.value as 'monthly' | 'yearly')} aria-label="Billing period">
              <option value="monthly">Monthly</option>
              <option value="yearly">Yearly</option>
            </select>
            <button type="button" className="btn-brand" disabled={busy || !changePlan} onClick={change}>Change plan</button>
          </div>
          <p className="mt-1 text-xs text-[var(--ss-muted)]">An upgrade applies now; a downgrade applies at the end of the current period.</p>
        </div>
      )}

      {!isFree && record.razorpay_configured && (
        <div className="mt-4">
          <p className="field-label">Top up processing minutes</p>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">Buy 60 processing minutes, valid 180 days — for paid plans only.</p>
          <button type="button" className="btn-outline mt-2" disabled={busy} onClick={buyTopup}>Buy 60 minutes</button>
          {topupMsg && <p role="status" className="mt-2 text-sm text-[var(--ss-muted)]">{topupMsg}</p>}
        </div>
      )}

      {record.payments.length > 0 && (
        <div className="mt-5">
          <p className="field-label">Payment history</p>
          <ul className="mt-2 space-y-2 text-sm">
            {record.payments.slice(0, 5).map((p) => (
              <li key={`${p.razorpay_payment_id ?? p.razorpay_order_id}-${p.created_at}`} className="flex flex-wrap justify-between gap-2">
                <span className="text-[var(--ss-muted)]">{new Date(p.created_at * 1000).toLocaleDateString()}</span>
                <span className="font-medium">
                  {formatMoney((p.amount_paise ?? 0) / 100, (p.currency || currency) as 'INR' | 'USD')} · {p.status}
                  {p.failure_reason ? ` — ${p.failure_reason}` : ''}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <p className="mt-4 text-sm text-[var(--ss-muted)]">
        <Link href="/refund" className="underline">Refund policy</Link>
        {' · '}
        <Link href="/dashboard/upgrade" className="underline">Upgrade / change plan</Link>
      </p>
    </section>
  );
}

/** Load the Razorpay Checkout script once (the subscribe flow on
 *  the Upgrade page and the top-up button above both use it).
 *  See loadRazorpayCheckout in lib/api.ts. */

/** Profile + plan + usage, rendered from server data only. Used by
 *  /dashboard/profile and by the temporary preview route (deleted
 *  after screenshots) — the page itself only fetches and passes data. */
export default function ProfileView({ data }: { data: ProfileData }) {
  const { me, usage, sub, storage, plans, currency, country, billing } = data;
  const plan = plans.find((p) => p.slug === sub.plan_slug);
  const isYearly = sub.billing === 'yearly';
  const countryName = country ? COUNTRY_OPTIONS.find((c) => c.code === country)?.name ?? country : null;

  // Price for the current billing period, from the server plan list.
  // Yearly shows the yearly total plus the per-month figure; when a
  // plan has yearly billing switched off, fall back to the monthly price.
  let priceText: string | null = null;
  if (plan) {
    // Prices are stored in minor units (paise / cents) — divide by
    // 100 for display. The public endpoint nulls the non-resolved
    // currency, so a null here just means "not this currency".
    if (isYearly && plan.yearly_enabled) {
      const total = ((currency === 'INR' ? plan.price_yearly_total_inr_paise : plan.price_yearly_total_usd_cents) ?? 0) / 100;
      const perMonth = ((currency === 'INR' ? plan.price_yearly_monthly_equiv_inr_paise : plan.price_yearly_monthly_equiv_usd_cents) ?? 0) / 100;
      priceText = `${formatMoney(total, currency)} billed yearly (${formatMoney(perMonth, currency)} / month)`;
    } else {
      const monthly = ((currency === 'INR' ? plan.price_monthly_inr_paise : plan.price_monthly_usd_cents) ?? 0) / 100;
      priceText = `${formatMoney(monthly, currency)} / month`;
    }
  }

  const periodStart = fmtDate(sub.period_start);
  const periodEnd = fmtDate(sub.period_end);
  const isFree = sub.plan_slug === 'starter' || (plan != null && ((currency === 'INR' ? plan.price_monthly_inr_paise : plan.price_monthly_usd_cents) ?? 0) === 0);

  const storagePct = Math.min(100, storage.percent_used);

  const weeklyUnlimited = usage.weekly.limit >= UNLIMITED;

  return (
    <div>
      <div>
        <h1 className="page-title md:text-4xl">Profile</h1>
        <p className="mt-1 text-[var(--ss-muted)]">Your account, plan and usage.</p>
      </div>

      {/* 1. Profile */}
      <section className="surface mt-6 p-5" aria-label="Profile">
        <h2 className="section-title">Account</h2>
        <dl className="mt-3 space-y-2 text-sm">
          <div className="flex flex-wrap justify-between gap-2">
            <dt className="text-[var(--ss-muted)]">Account email</dt>
            <dd className="font-medium">{me.email}</dd>
          </div>
          {me.name && (
            <div className="flex flex-wrap justify-between gap-2">
              <dt className="text-[var(--ss-muted)]">Name</dt>
              <dd className="font-medium">{me.name}</dd>
            </div>
          )}
          <div className="flex flex-wrap justify-between gap-2">
            <dt className="text-[var(--ss-muted)]">Current plan</dt>
            <dd className="font-medium">{sub.plan_name}</dd>
          </div>
          <div className="flex flex-wrap justify-between gap-2">
            <dt className="text-[var(--ss-muted)]">Billing currency</dt>
            <dd className="font-medium">
              {countryName ? `${countryName} (${country}) — ${currency}` : 'India pays in ₹, everywhere else in $'}
            </dd>
          </div>
        </dl>
      </section>

      {/* 2. Current plan */}
      <section className="surface mt-6 p-5" aria-label="Current plan">
        <h2 className="section-title">Current plan</h2>
        <p className="mt-1 stat-num">{sub.plan_name}</p>
        <dl className="mt-3 space-y-2 text-sm">
          <div className="flex flex-wrap justify-between gap-2">
            <dt className="text-[var(--ss-muted)]">Billing</dt>
            <dd className="font-medium">{isYearly ? 'Yearly' : 'Monthly'}</dd>
          </div>
          {periodStart && (
            <div className="flex flex-wrap justify-between gap-2">
              <dt className="text-[var(--ss-muted)]">Period starts</dt>
              <dd className="font-medium">{periodStart}</dd>
            </div>
          )}
          {periodEnd && (
            <div className="flex flex-wrap justify-between gap-2">
              <dt className="text-[var(--ss-muted)]">Period ends</dt>
              <dd className="font-medium">{periodEnd}</dd>
            </div>
          )}
          <div className="flex flex-wrap justify-between gap-2">
            <dt className="text-[var(--ss-muted)]">Status</dt>
            <dd className="font-medium">{sub.is_active ? 'Active' : 'Not active'}</dd>
          </div>
          {priceText && (
            <div className="flex flex-wrap justify-between gap-2">
              <dt className="text-[var(--ss-muted)]">Price</dt>
              <dd className="font-medium">{priceText}</dd>
            </div>
          )}
        </dl>
        <Link href="/dashboard/upgrade" className="btn-brand mt-4">
          {isFree ? 'Upgrade plan' : 'Change plan'}
        </Link>
      </section>

      {/* 2b. Automatic renewal */}
      <BillingSection billing={billing} sub={sub} plans={plans} isFree={isFree} currency={currency} />

      {/* 3. Usage */}
      <section className="surface mt-6 p-5" aria-label="Usage">
        <h2 className="section-title">Usage this week</h2>

        <UsageMeters />
        <h3 className="mt-4 text-sm font-semibold">Processing minutes</h3>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          <strong className="text-[var(--ss-text)]">{fmtNum(usage.weekly.used)} min used</strong> of{' '}
          {weeklyUnlimited ? 'unlimited' : `${fmtNum(usage.weekly.limit)} min`}
          {' · '}
          <strong className="text-[var(--ss-text)]">{fmtNum(Math.max(0, usage.weekly.limit - usage.weekly.used))} min left</strong>
          {usage.weekly.resets_at && (
            <> · resets {new Date(usage.weekly.resets_at).toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}</>
          )}
        </p>
        {!weeklyUnlimited && <Bar pct={usage.weekly.limit > 0 ? (usage.weekly.used / usage.weekly.limit) * 100 : 0} />}

        <p className="mt-2 text-sm text-[var(--ss-muted)]">
          Earn bonus minutes by inviting friends — your referral code is on the{' '}
          <Link href="/dashboard/referrals" className="font-semibold text-brand">Refer &amp; Earn page</Link>.
        </p>

        <h3 className="mt-5 text-sm font-semibold">Storage</h3>
        <p className="mt-1 text-sm text-[var(--ss-muted)]">
          <strong className="text-[var(--ss-text)]">{storage.usage_gb.toFixed(2)} GB used</strong> of {storage.limit_gb} GB
          {' · '}
          {storagePct.toFixed(0)}% used
        </p>
        <Bar pct={storagePct} over={storage.over_quota} />
        {storage.over_quota && (
          <p role="alert" className="mt-2 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">
            Storage full — delete old projects to free space, then upload again.
          </p>
        )}
        {storage.projects.length > 0 && (
          <ul className="mt-4 space-y-2">
            {storage.projects.map((p) => (
              <li key={p.project_id} className="flex flex-wrap justify-between gap-2 rounded-lg border border-[var(--ss-line)] px-3 py-2 text-sm">
                <span className="font-medium">{p.name ?? p.project_id}</span>
                <span className="text-[var(--ss-muted)]">
                  {fmtBytes(p.total_bytes)}
                  {p.expires_at ? ` · expires ${fmtDate(p.expires_at) ?? p.expires_at}` : ' · no expiry'}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* 4. How usage works — every claim verified against the backend:
       *  the weekly reset zeroes usage at the user's billing-anchored
       *  week start (7 days from the renewal date, never Monday) and
       *  nothing carries over; a failed render releases the whole
       *  hold, so it never deducts minutes (render.py); deleting a
       *  project deletes its files and the meter sums real files on
       *  every call (storage_usage.py), but it never refunds minutes
       *  already spent. */}
      <section className="surface mt-6 p-5" aria-label="How usage works">
        <h2 className="section-title">How usage works</h2>
        <ul className="mt-3 list-disc space-y-2 pl-5 text-sm text-[var(--ss-muted)]">
          <li>Your weekly processing minutes reset at the start of your billing-anchored week — 7 days from your renewal date, never Monday. Unused minutes do not roll over.</li>
          <li>Minutes are charged once per video at analysis. Re-renders cost no extra minutes.</li>
          <li>A failed render never deducts minutes.</li>
          <li>Deleting a project frees its storage immediately. It does not refund minutes already spent on processing.</li>
        </ul>
      </section>
    </div>
  );
}
