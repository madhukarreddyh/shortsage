'use client';
import { useEffect, useState } from 'react';
import { notFound } from 'next/navigation';
import Link from 'next/link';
import { ApiError, fetchApiAccess, fetchMyApiAnalytics, fetchMyApiWallet, type ApiAnalytics, type ApiWallet } from '@/lib/api';

/** Business wallet + analytics dashboard — Business API buyers ONLY.
 *  Anyone else gets the same 404 as a nonexistent route: the server
 *  answers 404 on the wallet/analytics endpoints, and this page
 *  renders notFound() on that answer. There is no menu item or link
 *  to this page for anyone else (see DashboardNav). */
export default function ApiDashboard() {
  const [wallet, setWallet] = useState<ApiWallet | null>(null);
  const [analytics, setAnalytics] = useState<ApiAnalytics | null>(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    (async () => {
      try {
        const access = await fetchApiAccess();
        if (!access.has_access) { setMissing(true); return; }
        setWallet(await fetchMyApiWallet());
        setAnalytics(await fetchMyApiAnalytics());
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) setMissing(true);
        else setError(e instanceof Error ? e.message : 'Could not load the API dashboard.');
      }
    })();
  }, []);

  if (missing) notFound();
  if (error) return <main className="mx-auto max-w-4xl px-4 py-16"><p className="text-[var(--ss-muted)]">{error}</p></main>;
  if (!wallet || !analytics) return <main className="mx-auto max-w-4xl px-4 py-16"><p className="text-[var(--ss-muted)]">Loading…</p></main>;

  return (
    <main className="mx-auto max-w-4xl px-4 py-16">
      <h1 className="text-3xl font-bold">API wallet and analytics</h1>
      <p className="mt-2 text-[var(--ss-muted)]">Business API plan ({wallet.plan_name}). API usage is tracked separately from app usage, from the same minutes system.</p>

      <h2 className="mt-8 text-xl font-semibold">Business wallet</h2>
      <dl className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-3">
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Weekly limit</dt><dd className="text-lg font-semibold">{wallet.weekly_limit_minutes ?? 'Custom'}</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Used this week</dt><dd className="text-lg font-semibold">{wallet.weekly_used_minutes} min</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Left this week</dt><dd className="text-lg font-semibold">{wallet.weekly_remaining_minutes ?? '—'} min</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">API used this week</dt><dd className="text-lg font-semibold">{wallet.api_minutes_used_this_week} min</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">API used (total)</dt><dd className="text-lg font-semibold">{wallet.api_minutes_used_total} min</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Top-up minutes</dt><dd className="text-lg font-semibold">{wallet.topup_minutes} min</dd></div>
      </dl>
      {wallet.week_resets_at && <p className="mt-2 text-sm text-[var(--ss-muted)]">Week resets {new Date(wallet.week_resets_at).toLocaleString()}.</p>}

      <h2 className="mt-8 text-xl font-semibold">Analytics</h2>
      <dl className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-3">
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Total requests</dt><dd className="text-lg font-semibold">{analytics.total_requests}</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Successful / failed</dt><dd className="text-lg font-semibold">{analytics.successful_requests} / {analytics.failed_requests}</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Error rate</dt><dd className="text-lg font-semibold">{(analytics.error_rate * 100).toFixed(1)}%</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Average latency</dt><dd className="text-lg font-semibold">{analytics.avg_latency_ms} ms</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">p95 latency</dt><dd className="text-lg font-semibold">{analytics.p95_latency_ms} ms</dd></div>
        <div className="rounded-lg border border-[var(--ss-line)] p-3"><dt className="text-sm text-[var(--ss-muted)]">Minutes per request</dt><dd className="text-lg font-semibold">{analytics.minutes_per_request}</dd></div>
      </dl>

      <h3 className="mt-6 font-semibold">Top endpoints</h3>
      <ul className="mt-2 space-y-1 text-sm text-[var(--ss-muted)]">
        {analytics.top_endpoints.map((t) => (<li key={t.endpoint}><code>{t.endpoint}</code> — {t.requests} requests</li>))}
        {analytics.top_endpoints.length === 0 && <li>No requests yet.</li>}
      </ul>

      <h3 className="mt-6 font-semibold">Error codes</h3>
      <ul className="mt-2 space-y-1 text-sm text-[var(--ss-muted)]">
        {Object.entries(analytics.error_codes).map(([code, n]) => (<li key={code}><code>{code}</code> — {n}</li>))}
        {Object.keys(analytics.error_codes).length === 0 && <li>No errors recorded.</li>}
      </ul>

      <h3 className="mt-6 font-semibold">Busiest hours (UTC)</h3>
      <ul className="mt-2 space-y-1 text-sm text-[var(--ss-muted)]">
        {Object.entries(analytics.busiest_hours_utc).map(([h, n]) => (<li key={h}>{h}:00 — {n} requests</li>))}
        {Object.keys(analytics.busiest_hours_utc).length === 0 && <li>No requests yet.</li>}
      </ul>

      <h3 className="mt-6 font-semibold">Busiest days</h3>
      <ul className="mt-2 space-y-1 text-sm text-[var(--ss-muted)]">
        {Object.entries(analytics.busiest_days).map(([d, n]) => (<li key={d}>{d} — {n} requests</li>))}
        {Object.keys(analytics.busiest_days).length === 0 && <li>No requests yet.</li>}
      </ul>

      <h3 className="mt-6 font-semibold">Usage over time</h3>
      <ul className="mt-2 space-y-1 text-sm text-[var(--ss-muted)]">
        {analytics.usage_over_time.map((d) => (<li key={d.date}>{d.date} — {d.requests} requests, {d.failures} failed, {d.minutes} min</li>))}
        {analytics.usage_over_time.length === 0 && <li>No requests yet.</li>}
      </ul>

      <h3 className="mt-6 font-semibold">Webhook deliveries</h3>
      <p className="mt-2 text-sm text-[var(--ss-muted)]">
        {analytics.webhook_deliveries.total} deliveries — {analytics.webhook_deliveries.delivered} delivered, {analytics.webhook_deliveries.failed} failed.
      </p>

      <p className="mt-8">
        <Link href="/dashboard/api/keys" className="underline">Manage API keys and webhooks</Link>
        {' — '}
        <Link href="/developers" className="underline">API docs</Link>
      </p>
    </main>
  );
}
