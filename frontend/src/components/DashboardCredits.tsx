'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { fetchCredits, fetchSubscription, type CreditBalance, type SubscriptionInfo } from '@/lib/api';

/** Dashboard credits card — everything shown comes from the server
 *  (GET /api/billing/credits + /api/billing/subscription). The
 *  frontend never computes a balance or a plan cap itself. */
export default function DashboardCredits() {
  const [credits, setCredits] = useState<CreditBalance | null>(null);
  const [sub, setSub] = useState<SubscriptionInfo | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      try {
        const [c, s] = await Promise.all([fetchCredits(), fetchSubscription()]);
        setCredits(c);
        setSub(s);
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Could not load your credits.');
      }
    })();
  }, []);

  if (error) {
    return (
      <div className="card p-5">
        <p className="text-sm text-gray-400">Plan &amp; credits</p>
        <p className="mt-1 text-sm text-red-300">{error}</p>
        <Link href="/dashboard/upgrade" className="mt-3 inline-block text-sm font-semibold text-[#A78BFA]">Upgrade plan →</Link>
      </div>
    );
  }

  if (!credits || !sub) {
    return (
      <div className="card p-5">
        <p className="text-sm text-gray-400">Plan &amp; credits</p>
        <p className="mt-1 text-2xl font-bold">Loading…</p>
      </div>
    );
  }

  return (
    <div className="card p-5">
      <p className="text-sm text-gray-400">Plan &amp; credits</p>
      <p className="mt-1 text-2xl font-bold">{credits.plan_name}</p>
      <p className="mt-2 text-sm text-gray-300">
        <strong className="text-white">{Math.floor(credits.minutes_remaining)} min</strong> left of {Math.floor(credits.minutes_total)} min
        {' · '}
        <strong className="text-white">{credits.clips_remaining} clips</strong> left of {credits.clips_total}
      </p>
      <p className="mt-1 text-xs text-gray-500">
        {sub.billing === 'yearly' ? 'Yearly billing' : 'Monthly billing'}
        {sub.period_end ? ` · renews ${new Date(sub.period_end).toLocaleDateString()}` : ''}
      </p>
      <Link href="/dashboard/upgrade" className="mt-3 inline-block text-sm font-semibold text-[#A78BFA]">Upgrade plan →</Link>
    </div>
  );
}
