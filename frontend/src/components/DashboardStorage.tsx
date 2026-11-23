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

  if (error) {
    return (
      <div className="surface p-5">
        <p className="text-sm text-[var(--ss-muted)]">Storage</p>
        <p className="mt-1 text-sm text-red-300">{error}</p>
      </div>
    );
  }

  if (!storage) {
    return (
      <div className="surface p-5">
        <p className="text-sm text-[var(--ss-muted)]">Storage</p>
        <p className="mt-1 stat-num">Loading…</p>
      </div>
    );
  }

  const pct = Math.min(100, storage.percent_used);
  const barColor = storage.over_quota ? 'bg-red-500' : pct >= 80 ? 'bg-amber-500' : 'bg-[var(--ss-ember)]';

  return (
    <div className="surface p-5">
      <p className="text-sm text-[var(--ss-muted)]">Storage</p>
      <p className="mt-1 stat-num">
        {storage.usage_gb.toFixed(2)} GB <span className="text-base font-normal text-[var(--ss-muted)]">of {storage.limit_gb} GB</span>
      </p>
      <div className="mt-3 h-2 w-full overflow-hidden rounded-lg bg-[var(--ss-line)]" role="progressbar" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100}>
        <div className={`h-full ${barColor}`} style={{ width: `${pct}%` }} />
      </div>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">
        {storage.over_quota
          ? 'Storage full — delete old projects to free space, then upload again.'
          : `${pct.toFixed(0)}% used on the ${storage.plan_name} plan.`}
      </p>
      <Link href="/dashboard/upgrade" className="mt-3 inline-block text-sm font-semibold text-brand">Upgrade plan →</Link>
    </div>
  );
}
