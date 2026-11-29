'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { fetchPlans, fetchSubscription, fetchUsage, type Plan, type SubscriptionInfo, type UsageSummary } from '@/lib/api';
import { formatResetsIn } from '@/lib/limits';

/** Dashboard credits card — everything shown comes from the
 *  server (GET /api/usage + /api/billing/subscription). Limits are
 *  WEEKLY ONLY: one weekly meter with the actual reset date/time
 *  (the week is 7 days from the billing/renewal date, never
 *  Monday), plus Extra minutes in the Usage section below. The
 *  monthly credits balance is gone. The frontend never computes a
 *  balance or a plan cap itself. */
export default function DashboardCredits() {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [sub, setSub] = useState<SubscriptionInfo | null>(null);
  const [plans, setPlans] = useState<Plan[] | null>(null);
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
    // Best-effort: only used to explain a week whose limit is
    // higher than the current plan's (a mid-week downgrade keeps
    // the higher limit until the reset). If it fails, the note
    // simply does not show — the minutes themselves are unaffected.
    fetchPlans().then(setPlans).catch(() => setPlans(null));
  }, []);

  const card = 'flex flex-col justify-between rounded-2xl border border-[var(--ss-line)] bg-[var(--ss-surface)] p-6 transition-colors hover:border-[var(--ss-line-strong)]';

  if (error) {
    return (
      <div className={card}>
        <div className="space-y-4">
          <p className="text-xs font-medium uppercase tracking-wider text-[var(--ss-muted)]">Plan &amp; processing minutes</p>
          <p className="text-sm text-red-300">{error}</p>
        </div>
        <div className="mt-6 flex items-center justify-between border-t border-[var(--ss-line)] pt-4">
          <span className="font-mono text-xs text-[var(--ss-muted)]">Could not load billing</span>
          <Link href="/dashboard/upgrade" className="inline-flex items-center gap-1 text-xs font-semibold text-brand hover:underline">Upgrade plan <span aria-hidden>→</span></Link>
        </div>
      </div>
    );
  }

  if (!usage || !sub) {
    return (
      <div className={card}>
        <div className="space-y-4">
          <p className="text-xs font-medium uppercase tracking-wider text-[var(--ss-muted)]">Plan &amp; processing minutes</p>
          <p className="text-xl font-bold tracking-tight text-[var(--ss-text)]">Loading…</p>
        </div>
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
  // A week whose limit is higher than the current plan's: the user
  // held a higher plan earlier this week, and a downgrade does not
  // cut the week's allowance until the reset. Say so plainly, or
  // the card reads as if the Free plan gave 350 minutes.
  const planLimit = plans?.find((p) => p.slug === sub.plan_slug)?.weekly_minutes ?? null;
  const keepsHigherLimit = planLimit != null && limit > planLimit;

  return (
    <div className={card}>
      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium uppercase tracking-wider text-[var(--ss-muted)]">Plan &amp; processing minutes</span>
          <span className="chip-pill">{sub.plan_name}</span>
        </div>
        <div>
          <div className="mb-2 flex items-baseline justify-between">
            <span className="text-xl font-bold tracking-tight text-[var(--ss-text)]">{left} min</span>
            <span className="text-xs text-[var(--ss-muted)]">left of {limit} min this week</span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100} aria-label="Weekly processing minutes used">
            <div
              className={`h-full rounded-full transition-all ${out ? 'bg-red-500' : pct >= 80 ? 'bg-amber-500' : 'bg-[var(--ss-accent)]'}`}
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>
        <p className="text-xs leading-relaxed text-[var(--ss-muted)]">
          {resetDate ? `Resets ${resetDate}` : 'Resets at the start of the next week'}
          {resets ? ` (${resets.toLowerCase()})` : ''}
          {' · '}Unused weekly minutes do not roll over.
        </p>
        {keepsHigherLimit && (
          <p className="rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] p-3 text-sm text-[var(--ss-muted)]">
            Your limit is {limit} min this week because you had a higher plan earlier this week. It goes back to {planLimit} min when your week resets{resetDate ? ` on ${resetDate}` : ''}.
          </p>
        )}
        {out && (
          <p role="alert" className="rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-200">
            You&apos;ve used all your processing minutes for this week. Top up or upgrade to keep going.
          </p>
        )}
      </div>
      <div className="mt-6 flex items-center justify-between border-t border-[var(--ss-line)] pt-4">
        <span className="font-mono text-xs text-[var(--ss-muted)]">
          {sub.billing === 'yearly' ? 'Yearly billing' : 'Monthly billing'}
          {sub.period_end ? ` · renews ${new Date(sub.period_end).toLocaleDateString()}` : ''}
        </span>
        <Link href="/dashboard/upgrade" className="inline-flex items-center gap-1 text-xs font-semibold text-brand hover:underline">Upgrade plan <span aria-hidden>→</span></Link>
      </div>
    </div>
  );
}
