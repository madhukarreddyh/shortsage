'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { fetchUsage, type MinuteBucket, type UsageSummary } from '@/lib/api';
import { formatResetsIn } from '@/lib/limits';

/** "Usage this week" — the week's processing minutes, the Extra
 *  minutes buckets (top-up, referral, promo, bonus) and storage,
 *  all from GET /api/usage. Nothing here is hardcoded: the bucket
 *  list, the expiry dates and the reset time all come from the
 *  server. */
const BUCKET_LABELS: Record<string, string> = {
  topup: 'Top-up',
  referral: 'Referral',
  promo: 'Promo',
  admin_grant: 'Bonus',
  compensation: 'Goodwill credit',
};

function bucketLabel(source: string): string {
  return BUCKET_LABELS[source] ?? source;
}

function formatUsedBytes(bytes: number): string {
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} KB`;
  if (bytes < 1_000_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`;
  return `${(bytes / 1_000_000_000).toFixed(2)} GB`;
}

export default function DashboardUsage() {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    fetchUsage()
      .then(setUsage)
      .catch((e) => setError(e instanceof Error ? e.message : 'Could not load your usage.'));
  }, []);

  const shell = 'rounded-2xl border border-[var(--ss-line)] bg-[var(--ss-surface)] p-6 md:p-7';

  if (error) {
    return (
      <section className={shell} data-purpose="usage-breakdown">
        <h2 className="text-base font-semibold tracking-tight text-[var(--ss-text)]">Usage this week</h2>
        <p className="mt-2 text-sm text-red-300">{error}</p>
      </section>
    );
  }

  if (!usage) {
    return (
      <section className={shell} data-purpose="usage-breakdown">
        <h2 className="text-base font-semibold tracking-tight text-[var(--ss-text)]">Usage this week</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Loading…</p>
      </section>
    );
  }

  const used = Math.max(0, Math.floor(usage.weekly.used));
  const limit = Math.max(0, Math.floor(usage.weekly.limit));
  const left = Math.max(0, limit - used);
  const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;
  const resets = formatResetsIn(usage.weekly.resets_at);
  const resetDate = usage.weekly.resets_at
    ? new Date(usage.weekly.resets_at).toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
    : '';
  const extra = Math.max(0, Math.floor(usage.extra_minutes ?? 0));
  const liveBuckets: MinuteBucket[] = (usage.buckets ?? []).filter((b) => Math.floor(b.minutes_remaining) > 0);
  const usedBytes = Math.max(0, usage.storage?.used_bytes ?? 0);
  const limitBytes = Math.max(0, usage.storage?.limit_bytes ?? 0);
  const storagePct = limitBytes > 0 ? Math.min(100, (usedBytes / limitBytes) * 100) : 0;

  return (
    <section className={`${shell} space-y-6`} data-purpose="usage-breakdown">
      <h2 className="text-base font-semibold tracking-tight text-[var(--ss-text)]">Usage this week</h2>
      <div className="space-y-6">
        {/* This week */}
        <div className="space-y-2">
          <div className="flex flex-col justify-between gap-1 text-sm sm:flex-row sm:items-center">
            <span className="font-medium text-[var(--ss-text)]">This week</span>
            <span className="text-xs text-[var(--ss-muted)]">
              <strong className="font-semibold text-[var(--ss-text)]">{used} of {limit} processing minutes</strong> · {left} left
            </span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100} aria-label="Weekly processing minutes used">
            <div className="h-full rounded-full bg-[var(--ss-accent)]" style={{ width: `${pct}%` }} />
          </div>
          <p className="text-[11px] text-[var(--ss-muted)]">
            {resetDate ? `Resets ${resetDate}` : 'Resets at the start of the next week'}
            {resets ? ` (${resets.toLowerCase()})` : ''}
          </p>
        </div>

        {/* Extra minutes */}
        <div className="space-y-2 border-t border-[var(--ss-line)] pt-4">
          <div className="flex items-center justify-between text-sm">
            <span className="font-medium text-[var(--ss-text)]">Extra minutes</span>
            <span className="text-xs text-[var(--ss-muted)]"><strong className="font-semibold text-[var(--ss-text)]">{extra} processing minutes</strong> left</span>
          </div>
          <p className="text-xs text-[var(--ss-muted)]">
            Top-up, referral, promo and bonus minutes, all in one place. They are used after your plan minutes, oldest expiry first.
          </p>
          {liveBuckets.length === 0 ? (
            <div className="rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] p-3 text-xs text-[var(--ss-muted)]">
              No Extra minutes yet. Buy a top-up pack, or earn referral minutes by inviting a friend.
            </div>
          ) : (
            <ul className="space-y-1.5">
              {liveBuckets.map((b) => (
                <li key={b.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--ss-line)] bg-[var(--ss-raised)] px-3 py-2 text-xs">
                  <span className="font-medium text-[var(--ss-text)]">{bucketLabel(b.source)}</span>
                  <span className="text-[var(--ss-muted)]">
                    {Math.floor(b.minutes_remaining)} min left
                    {b.expires_at ? ` · expires ${new Date(b.expires_at).toLocaleDateString()}` : ''}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <p className="text-[11px] text-[var(--ss-muted)]">
            Top-up minutes expire 6 months after you buy them. You can use them any time within those 6 months.
          </p>
        </div>

        {/* Storage */}
        <div className="space-y-2 border-t border-[var(--ss-line)] pt-4">
          <div className="flex items-center justify-between text-sm">
            <span className="font-medium text-[var(--ss-text)]">Storage</span>
            <span className="text-xs text-[var(--ss-muted)]"><strong className="font-semibold text-[var(--ss-text)]">{formatUsedBytes(usedBytes)} used</strong> of {limitBytes > 0 ? `${(limitBytes / 1_000_000_000).toFixed(2)} GB` : '—'}</span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(storagePct)} aria-valuemin={0} aria-valuemax={100} aria-label="Storage used">
            <div className="h-full rounded-full bg-[var(--ss-accent)]" style={{ width: `${storagePct}%` }} />
          </div>
          <p className="text-xs text-[var(--ss-muted)]">
            Unused weekly minutes do not roll over — your week resets
            {resetDate ? ` on ${resetDate}` : ''}
            {usage.timezone ? ` (${usage.timezone})` : ''}.
          </p>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3 pt-4">
        <Link href="/dashboard/upgrade" className="rounded-xl bg-[var(--ss-accent)] px-4 py-2 text-xs font-semibold tracking-wide text-black shadow-md transition-all hover:bg-[var(--ss-accent-deep)]">
          Upgrade plan
        </Link>
        <Link href="/dashboard/topup" className="rounded-xl border border-[var(--ss-line-strong)] bg-[var(--ss-raised)] px-4 py-2 text-xs font-semibold tracking-wide text-[var(--ss-text)] transition-all hover:bg-[var(--ss-line)]">
          Buy minutes
        </Link>
      </div>
    </section>
  );
}
