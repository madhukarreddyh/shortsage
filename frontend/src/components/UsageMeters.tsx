'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { ApiError, fetchUsage, type UsageSummary, type UsageWindow } from '@/lib/api';
import { formatResetsIn } from '@/lib/limits';
import { bucketMinutesLeft, bucketSourceLabel, formatBucketExpiry, isExtraMinutesLow } from '@/lib/topup';

function fmtBytes(bytes: number): string {
  const gb = bytes / 1_000_000_000;
  if (gb >= 1) return `${gb.toFixed(2)} GB`;
  const mb = bytes / 1_000_000;
  if (mb >= 1) return `${mb.toFixed(1)} MB`;
  return `${Math.round(bytes / 1000)} KB`;
}

/** The actual reset date/time, in the user's timezone — the week
 *  is 7 days from the billing/renewal date, never Monday. */
function formatResetDate(resetsAt: string | null | undefined): string {
  if (!resetsAt) return '';
  const d = new Date(resetsAt);
  if (!Number.isFinite(d.getTime())) return '';
  return d.toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

/** One meter: "40 of 90 processing minutes" + a progress bar +
 *  a live "Resets in..." countdown from the server's resets_at. */
function Meter({ label, window }: { label: string; window: UsageWindow }) {
  const used = Math.max(0, Math.floor(window.used));
  const limit = Math.max(0, Math.floor(window.limit));
  const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;
  const left = Math.max(0, limit - used);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 30000);
    return () => clearInterval(t);
  }, []);
  const resets = formatResetsIn(window.resets_at, now);
  const resetDate = formatResetDate(window.resets_at);
  const out = used >= limit && limit > 0;
  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm font-semibold">{label}</p>
        <p className="text-sm text-[var(--ss-muted)]">
          <strong className="text-[var(--ss-text)]">{used} of {limit} processing minutes</strong>
          {' · '}{left} left
        </p>
      </div>
      <div className="mt-2 h-2 w-full overflow-hidden rounded-lg bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100} aria-label={`${label} processing minutes used`}>
        <div
          className={`h-full rounded-lg transition-all ${out ? 'bg-red-500' : pct >= 80 ? 'bg-amber-500' : 'bg-[var(--ss-accent)]'}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <p className="mt-1 text-xs text-[var(--ss-faint)]">
        {resetDate ? `Resets ${resetDate}` : 'Resets at the start of the next week'}
        {resets ? ` (${resets.toLowerCase()})` : ''}
      </p>
    </div>
  );
}

/** Dashboard / Profile "Usage & Credits": this week's and Extra
 *  processing minutes, straight from GET /api/usage — the
 *  frontend never hardcodes a limit. Limits are WEEKLY ONLY: one
 *  weekly meter whose week is 7 days from the user's
 *  billing/renewal date (never Monday), with the actual reset
 *  date/time shown. Extra minutes is ONE unified list: top-up
 *  packs, referral rewards, promo and admin grants all appear
 *  together, each row labelled by source with its remaining
 *  minutes and expiry date. This is the ONLY place top-up and
 *  referral minutes appear — they are never shown in two separate
 *  sections. Plan minutes are used first; Extra minutes are used
 *  after them, oldest expiry first. 80%+ shows a warning; 100%
 *  shows the blocked state with Upgrade / Buy minutes buttons.
 *  Extra minutes under 20% (or under 10 minutes) show a
 *  low-balance notice. When the endpoint is not available yet, the
 *  card says so instead of showing made-up numbers. */
export default function UsageMeters() {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [error, setError] = useState('');
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    let alive = true;
    fetchUsage()
      .then((u) => { if (alive) setUsage(u); })
      .catch((e) => {
        if (!alive) return;
        // A 401 just means "not signed in" (public render) — stay
        // quiet; anything else is an honest load failure.
        if (e instanceof ApiError && e.status === 401) return;
        setError(e instanceof Error ? e.message : 'Could not load your usage.');
      })
      .finally(() => { if (alive) setLoaded(true); });
    return () => { alive = false; };
  }, []);

  if (!loaded) {
    return (
      <div className="surface p-5">
        <p className="text-sm text-[var(--ss-muted)]">Usage this week</p>
        <p className="mt-1 text-sm text-[var(--ss-faint)]">Loading…</p>
      </div>
    );
  }

  if (!usage) {
    if (error) {
      return (
        <div className="surface p-5">
          <p className="text-sm text-[var(--ss-muted)]">Usage this week</p>
          <p className="mt-1 text-sm text-[var(--ss-muted)]">Could not load your usage right now — {error}</p>
        </div>
      );
    }
    return null;
  }

  const weeklyPct = usage.weekly.limit > 0 ? (usage.weekly.used / usage.weekly.limit) * 100 : 0;
  const weeklyOut = usage.weekly.limit > 0 && usage.weekly.used >= usage.weekly.limit;
  const almostOut = !weeklyOut && weeklyPct >= 80;
  const blocked = weeklyOut;
  // Extra minutes: the server's total + the live buckets. Older
  // responses (or a missing field) fall back to the legacy
  // topup_minutes number and an empty list — never a guess.
  const buckets = usage.buckets ?? [];
  const extraRemaining = Math.max(0, Math.floor(usage.extra_minutes ?? usage.topup_minutes ?? 0));
  const extraLow = isExtraMinutesLow(extraRemaining, buckets);
  const storage = usage.storage;
  const storagePct = storage && storage.limit_bytes > 0
    ? Math.min(100, (storage.used_bytes / storage.limit_bytes) * 100)
    : 0;
  const storageFull = storage ? storage.limit_bytes > 0 && storage.used_bytes >= storage.limit_bytes : false;

  return (
    <div className="surface p-5">
      <p className="text-sm text-[var(--ss-muted)]">Usage this week</p>
      {almostOut && (
        <p role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          You&apos;re almost out of processing minutes for this week — upgrade or top up to keep going.
        </p>
      )}
      {blocked && (
        <p role="alert" className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-200">
          You&apos;ve used all your processing minutes for this week. Upgrade for more minutes, or top up for this video.
        </p>
      )}
      <div className="mt-4 space-y-4">
        <Meter label="This week" window={usage.weekly} />
      </div>

      <div className="mt-5 border-t border-[var(--ss-line)] pt-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <p className="text-sm font-semibold">Extra minutes</p>
          <p className="text-sm text-[var(--ss-muted)]">
            <strong className="text-[var(--ss-text)]">{extraRemaining} processing minutes</strong> left
          </p>
        </div>
        <p className="mt-1 text-xs text-[var(--ss-faint)]">
          Top-up, referral, promo and bonus minutes, all in one place. They are used after your plan minutes, oldest expiry first.
        </p>
        {extraLow && (
          <p role="alert" className="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
            Your Extra minutes are running low ({extraRemaining} left). Buy more minutes before they run out.
          </p>
        )}
        {buckets.length === 0 ? (
          <p className="mt-3 text-sm text-[var(--ss-muted)]">
            No Extra minutes yet. {extraRemaining > 0 ? '' : 'Buy a top-up pack, or earn referral minutes by inviting a friend.'}
          </p>
        ) : (
          <ul className="mt-3 space-y-2">
            {buckets.map((b) => (
              <li key={b.id} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 rounded-lg bg-[var(--ss-raised)] px-3 py-2 text-sm">
                <span>
                  <span className="font-semibold">{bucketSourceLabel(b.source)}</span>
                  {' · '}
                  <span className="text-[var(--ss-muted)]">{bucketMinutesLeft(b)} of {Math.floor(b.minutes_total)} processing minutes left</span>
                </span>
                <span className="text-xs text-[var(--ss-faint)]">{formatBucketExpiry(b.expires_at)}</span>
              </li>
            ))}
          </ul>
        )}
        <p className="mt-3 text-xs text-[var(--ss-faint)]">
          Top-up minutes expire 6 months after you buy them. You can use them any time within those 6 months.
        </p>
      </div>

      {storage && (
        <div className="mt-5 border-t border-[var(--ss-line)] pt-4">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <p className="text-sm font-semibold">Storage</p>
            <p className="text-sm text-[var(--ss-muted)]">
              <strong className="text-[var(--ss-text)]">{fmtBytes(storage.used_bytes)} used</strong>
              {' '}of {fmtBytes(storage.limit_bytes)}
            </p>
          </div>
          <div className="mt-2 h-2 w-full overflow-hidden rounded-lg bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(storagePct)} aria-valuemin={0} aria-valuemax={100} aria-label="Storage used">
            <div
              className={`h-full rounded-lg transition-all ${storageFull ? 'bg-red-500' : storagePct >= 80 ? 'bg-amber-500' : 'bg-[var(--ss-accent)]'}`}
              style={{ width: `${storagePct}%` }}
            />
          </div>
          {storageFull && (
            <p role="alert" className="mt-2 text-xs text-red-300">Storage full — delete old projects to free space, then upload again.</p>
          )}
        </div>
      )}

      <p className="mt-4 text-xs text-[var(--ss-faint)]">Unused weekly minutes do not roll over — your week resets on {formatResetDate(usage.weekly.resets_at) || 'your billing date'} ({usage.timezone}).</p>
      <div className="mt-4 flex flex-wrap gap-2">
        <Link href="/dashboard/upgrade" className="btn-brand">Upgrade plan</Link>
        <Link href="/dashboard/topup" className="btn-outline">Buy minutes</Link>
      </div>
    </div>
  );
}
