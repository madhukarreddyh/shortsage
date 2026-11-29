'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { fetchStorage, type StorageUsage } from '@/lib/api';

/** Dashboard storage meter — everything shown comes from the server
 *  (GET /api/me/storage): real on-disk bytes vs the plan's storage
 *  limit. Deleting a project drops the number immediately. When the
 *  meter is full it says so plainly and points at deleting old
 *  projects or upgrading — never a fake number. */
export default function DashboardStorage() {
  const [storage, setStorage] = useState<StorageUsage | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      try {
        setStorage(await fetchStorage());
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Could not load your storage.');
      }
    })();
  }, []);

  const card = 'flex flex-col justify-between rounded-2xl border border-[var(--ss-line)] bg-[var(--ss-surface)] p-6 transition-colors hover:border-[var(--ss-line-strong)]';

  if (error) {
    return (
      <div className={card}>
        <div className="space-y-4">
          <p className="text-xs font-medium uppercase tracking-wider text-[var(--ss-muted)]">Storage</p>
          <p className="text-sm text-red-300">{error}</p>
        </div>
      </div>
    );
  }

  if (!storage) {
    return (
      <div className={card}>
        <div className="space-y-4">
          <p className="text-xs font-medium uppercase tracking-wider text-[var(--ss-muted)]">Storage</p>
          <p className="text-xl font-bold tracking-tight text-[var(--ss-text)]">Loading…</p>
        </div>
      </div>
    );
  }

  const pct = Math.min(100, storage.percent_used);
  const barColor = storage.over_quota ? 'bg-red-500' : pct >= 80 ? 'bg-amber-500' : 'bg-[var(--ss-accent)]';

  return (
    <div className={card}>
      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium uppercase tracking-wider text-[var(--ss-muted)]">Storage</span>
          <span className="text-xs text-[var(--ss-muted)]">Tier limit</span>
        </div>
        <div>
          <div className="mb-2 flex items-baseline justify-between">
            <span className="text-xl font-bold tracking-tight text-[var(--ss-text)]">{storage.usage_gb.toFixed(2)} GB</span>
            <span className="text-xs text-[var(--ss-muted)]">of {storage.limit_gb} GB</span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100} aria-label="Storage used">
            <div className={`h-full rounded-full transition-all ${barColor}`} style={{ width: `${pct}%` }} />
          </div>
        </div>
        <p className="text-xs text-[var(--ss-muted)]">
          {storage.over_quota
            ? 'Storage full — delete old projects to free space, then upload again.'
            : storage.storage_warning && storage.storage_warning_message
              ? storage.storage_warning_message
              : `${pct.toFixed(0)}% used on the ${storage.plan_name} plan.`}
        </p>
      </div>
      <div className="mt-6 flex items-center justify-end border-t border-[var(--ss-line)] pt-4">
        <Link href="/dashboard/upgrade" className="inline-flex items-center gap-1 text-xs font-semibold text-brand hover:underline">Upgrade plan <span aria-hidden>→</span></Link>
      </div>
    </div>
  );
}
