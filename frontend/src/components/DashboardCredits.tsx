'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { fetchSubscription, fetchUsage, type SubscriptionInfo, type UsageSummary } from '@/lib/api';
import { formatResetsIn } from '@/lib/limits';

/** Dashboard credits card — everything shown comes from the
 *  server (GET /api/usage + /api/billing/subscription). Limits are
 *  WEEKLY ONLY: one weekly meter with the actual reset date/time
 *  (the week is 7 days from the billing/renewal date, never
 *  Monday), plus Extra minutes. The monthly credits balance is
 *  gone. The frontend never computes a balance or a plan cap
 *  itself. */
export default function DashboardCredits() {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [sub, setSub] = useState<SubscriptionInfo | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      try {
        const [u, s] = await Promise.all([fetchUsage(), fetchSubscription()]);
        setUsage(u);
        setSub(s);
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Could not load your usage.');
      }
    })();
  }, []);

  if (error) {
    return (
      <div className="surface p-5">
        <p className="text-sm text-[var(--ss-muted)]">Plan &amp; processing minutes</p>
        <p className="mt-1 text-sm text-red-300">{error}</p>
        <Link href="/dashboard/upgrade" className="mt-3 inline-block text-sm font-semibold text-brand">Upgrade plan →</Link>
      </div>
    );
  }

  if (!usage || !sub) {
    return (
      <div className="surface p-5">
        <p className="text-sm text-[var(--ss-muted)]">Plan &amp; processing minutes</p>
        <p className="mt-1 stat-num">Loading…</p>
      </div>
    );
  }

  const used = Math.max(0, Math.floor(usage.weekly.used));
  const limit = Math.max(0, Math.floor(usage.weekly.limit));
  const left = Math.max(0, limit - used);
  const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;
  const out = limit > 0 && used >= limit;
  const resets = formatResetsIn(usage.weekly.resets_at);
  const resetDate = usage.weekly.resets_at
    ? new Date(usage.weekly.resets_at).toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
    : '';
  const extra = Math.max(0, Math.floor(usage.extra_minutes ?? usage.topup_minutes ?? 0));

  return (
    <div className="surface p-5">
      <p className="text-sm text-[var(--ss-muted)]">Plan &amp; processing minutes</p>
      <p className="mt-1 stat-num">{sub.plan_name}</p>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">
        <strong className="text-[var(--ss-text)]">{left} min</strong> left of {limit} min this week
        {extra > 0 && (
          <>
            {' · '}
            <strong className="text-[var(--ss-text)]">{extra} Extra minutes</strong>
          </>
        )}
      </p>
      <div className="mt-2 h-2 w-full overflow-hidden rounded-lg bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100} aria-label="Weekly processing minutes used">
        <div
          className={`h-full rounded-lg transition-all ${out ? 'bg-red-500' : pct >= 80 ? 'bg-amber-500' : 'bg-[var(--ss-ember)]'}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <p className="mt-1 text-xs text-[var(--ss-faint)]">
        {resetDate ? `Resets ${resetDate}` : 'Resets at the start of the next week'}
        {resets ? ` (${resets.toLowerCase()})` : ''}
        {' · '}Unused weekly minutes do not roll over.
      </p>
      <p className="mt-1 text-xs text-[var(--ss-faint)]">
        {sub.billing === 'yearly' ? 'Yearly billing' : 'Monthly billing'}
        {sub.period_end ? ` · renews ${new Date(sub.period_end).toLocaleDateString()}` : ''}
      </p>
      {out && (
        <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-200">
          You&apos;ve used all your processing minutes for this week. Top up or upgrade to keep going.
        </p>
      )}
      <Link href="/dashboard/upgrade" className="mt-3 inline-block text-sm font-semibold text-brand">Upgrade plan →</Link>
    </div>
  );
}
