'use client';

import { useCallback, useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  fetchAdminActivityLive, fetchAdminActivityStats,
  type ActivityJob, type ActivityLive, type ActivityStats,
} from '@/lib/api';

/** Admin live activity: who is running what right now, plus
 *  daily stats and revenue. Every number is computed server-side
 *  from stored data — the page only displays it. The live list
 *  refreshes every 10 seconds; the range stats refresh with the
 *  range picker. A job that has not been touched for longer than
 *  the job timeout is shown separately as stale — its worker is
 *  gone, so it is never presented as running. */
const RANGES = [
  { value: 'day', label: 'Day (last 24 h)' },
  { value: 'week', label: 'Week (last 7 d)' },
  { value: 'month', label: 'Month (last 30 d)' },
  { value: 'quarter', label: 'Quarter (last 90 d)' },
  { value: 'year', label: 'Year (last 365 d)' },
] as const;

function formatBytes(n: number): string {
  if (n <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(units.length - 1, Math.floor(Math.log(n) / Math.log(1024)));
  return `${(n / 1024 ** i).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function formatElapsed(seconds: number): string {
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h > 0 ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m ${String(sec).padStart(2, '0')}s`;
}

function stateBadge(state: ActivityJob['queue_state']) {
  const styles: Record<string, string> = {
    running: 'bg-emerald-500/15 text-emerald-300',
    queued: 'bg-amber-500/15 text-amber-300',
    waiting: 'bg-gray-500/15 text-gray-300',
    stale: 'bg-red-500/15 text-red-300',
  };
  return (
    <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${styles[state] ?? styles.waiting}`}>
      {state === 'running' ? 'Running' : state === 'queued' ? 'Queued' : state === 'waiting' ? 'Waiting' : 'Stale'}
    </span>
  );
}

export default function AdminActivity() {
  const [live, setLive] = useState<ActivityLive | null>(null);
  const [stats, setStats] = useState<ActivityStats | null>(null);
  const [range, setRange] = useState<string>('day');
  const [error, setError] = useState('');
  const [updatedAt, setUpdatedAt] = useState('');

  const loadLive = useCallback(async () => {
    try {
      setLive(await fetchAdminActivityLive());
      setUpdatedAt(new Date().toLocaleTimeString());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load live activity.');
    }
  }, []);

  const loadStats = useCallback(async (r: string) => {
    try {
      setStats(await fetchAdminActivityStats(r));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load stats.');
    }
  }, []);

  useEffect(() => { loadLive(); }, [loadLive]);
  useEffect(() => { loadStats(range); }, [range, loadStats]);
  useEffect(() => {
    const t = setInterval(loadLive, 10_000);
    return () => clearInterval(t);
  }, [loadLive]);

  const revenue = stats?.revenue;
  const currencies = revenue ? Array.from(new Set([
    ...Object.keys(revenue.plans), ...Object.keys(revenue.topups), ...Object.keys(revenue.total),
  ])).sort() : [];

  return (
    <AdminShell active="activity" title="Live activity" description="Who is running what right now, and how the product is doing. Every number is computed on the server from stored data. The live list refreshes every 10 seconds.">
      {error && <p role="alert" className="mb-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}

      <section className="card p-5">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-base font-semibold text-white">Running now</h2>
          <p className="text-xs text-gray-400">
            {live ? `${live.running_count} running · ${live.queued_count} queued · ${live.waiting_count} waiting · ${live.stale_count} stale` : 'Loading…'}
            {updatedAt && ` · updated ${updatedAt}`}
          </p>
        </div>
        {live && (
          <p className="mt-1 text-xs text-gray-400">
            Queue: {live.queue.pending_count} pending, {live.queue.active_count} active, capacity {live.queue.max_heavy_jobs ?? '—'} heavy jobs
            {live.queue.backend ? ` (${live.queue.backend})` : ''}.
          </p>
        )}
        {live === null ? (
          <p className="mt-4 text-sm text-gray-400">Loading…</p>
        ) : live.jobs.length === 0 ? (
          <p className="mt-4 text-sm text-gray-400">No jobs running right now.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr>
                  <th className="py-2 pr-3 font-semibold text-gray-300">User</th>
                  <th className="py-2 pr-3 font-semibold text-gray-300">Project / video</th>
                  <th className="py-2 pr-3 font-semibold text-gray-300">Stage</th>
                  <th className="py-2 pr-3 font-semibold text-gray-300">Progress</th>
                  <th className="py-2 pr-3 font-semibold text-gray-300">Elapsed</th>
                  <th className="py-2 font-semibold text-gray-300">State</th>
                </tr>
              </thead>
              <tbody>
                {live.jobs.map((job) => (
                  <tr key={job.id} className="border-t border-gray-800">
                    <td className="py-2 pr-3">{job.user_email ?? '—'}</td>
                    <td className="py-2 pr-3">{job.project_title ?? job.video_name ?? '—'}</td>
                    <td className="py-2 pr-3">
                      {job.stage_label}
                      {job.queue_position !== null && <span className="text-gray-400"> (#{job.queue_position} in queue)</span>}
                      {job.pro_wait && <span className="block text-xs text-amber-300">Waiting for Pro capacity</span>}
                    </td>
                    <td className="py-2 pr-3 tabular-nums">{job.percent.toFixed(0)}%</td>
                    <td className="py-2 pr-3 tabular-nums">{formatElapsed(job.elapsed_seconds)}</td>
                    <td className="py-2">{stateBadge(job.queue_state)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {live && live.stale_jobs.length > 0 && (
          <div className="mt-4">
            <h3 className="text-sm font-semibold text-red-300">Stale jobs (not touched for over {Math.round((live.queue.job_timeout_sec ?? 1800) / 60)} min — worker gone, not running)</h3>
            <ul className="mt-2 space-y-1 text-sm text-gray-400">
              {live.stale_jobs.map((job) => (
                <li key={job.id}>{job.user_email ?? '—'} · {job.project_title ?? job.video_name ?? '—'} · {job.stage_label} · {job.percent.toFixed(0)}%</li>
              ))}
            </ul>
          </div>
        )}
      </section>

      <section className="card mt-6 p-5">
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <h2 className="text-base font-semibold text-white">Stats &amp; revenue</h2>
          <label className="flex items-center gap-2 text-sm">
            Range
            <select className="input w-auto" value={range} onChange={(e) => setRange(e.target.value)}>
              {RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </select>
          </label>
        </div>
        {stats === null ? (
          <p className="mt-4 text-sm text-gray-400">Loading…</p>
        ) : (
          <>
            <p className="mt-1 text-xs text-gray-400">{stats.label} — {new Date(stats.start).toLocaleString()} to {new Date(stats.end).toLocaleString()}</p>
            <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-lg border border-gray-800 p-3">
                <p className="text-xs text-gray-400">New signups</p>
                <p className="mt-1 text-2xl font-semibold tabular-nums">{stats.users.signups_in_range}</p>
                <p className="text-xs text-gray-400">Total users {stats.users.total} · free {stats.users.free} · paid {stats.users.paid}</p>
              </div>
              <div className="rounded-lg border border-gray-800 p-3">
                <p className="text-xs text-gray-400">Free → paid conversions</p>
                <p className="mt-1 text-2xl font-semibold tabular-nums">{stats.conversions.count}</p>
                <p className="text-xs text-gray-400">{stats.conversions.rate_percent === null ? 'No signups in range' : `${stats.conversions.rate_percent}% of signups converted`}</p>
              </div>
              <div className="rounded-lg border border-gray-800 p-3">
                <p className="text-xs text-gray-400">Minutes used</p>
                <p className="mt-1 text-2xl font-semibold tabular-nums">{stats.usage.minutes_used.toFixed(1)}</p>
                <p className="text-xs text-gray-400">{stats.usage.videos_analysed} videos analysed · {stats.usage.renders} renders</p>
              </div>
              <div className="rounded-lg border border-gray-800 p-3">
                <p className="text-xs text-gray-400">Storage now</p>
                <p className="mt-1 text-2xl font-semibold tabular-nums">{formatBytes(stats.storage.now.total_bytes)}</p>
                <p className="text-xs text-gray-400">{stats.storage.now.users} users · {stats.storage.now.projects} projects</p>
              </div>
            </div>

            <h3 className="mt-6 text-sm font-semibold text-white">Revenue — successful payments only</h3>
            {currencies.length === 0 ? (
              <p className="mt-2 text-sm text-gray-400">No successful payments in this range.</p>
            ) : (
              <div className="mt-3 overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr>
                      <th className="py-2 pr-3 font-semibold text-gray-300">Currency</th>
                      <th className="py-2 pr-3 font-semibold text-gray-300">Plans</th>
                      <th className="py-2 pr-3 font-semibold text-gray-300">Offers (of plans)</th>
                      <th className="py-2 pr-3 font-semibold text-gray-300">Top-ups</th>
                      <th className="py-2 font-semibold text-gray-300">Entire total</th>
                    </tr>
                  </thead>
                  <tbody>
                    {currencies.map((cur) => (
                      <tr key={cur} className="border-t border-gray-800">
                        <td className="py-2 pr-3 font-semibold">{cur}</td>
                        <td className="py-2 pr-3 tabular-nums">{(revenue?.plans[cur] ?? 0).toFixed(2)}</td>
                        <td className="py-2 pr-3 tabular-nums">{(revenue?.offers[cur] ?? 0).toFixed(2)}</td>
                        <td className="py-2 pr-3 tabular-nums">{(revenue?.topups[cur] ?? 0).toFixed(2)}</td>
                        <td className="py-2 font-semibold tabular-nums">{(revenue?.total[cur] ?? 0).toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="mt-2 text-xs text-gray-500">Currencies are never summed together. Offers revenue is part of plans revenue, not added on top — the entire total is plans + top-ups.</p>
              </div>
            )}

            {stats.storage.snapshots.length > 0 && (
              <>
                <h3 className="mt-6 text-sm font-semibold text-white">Storage history (one snapshot per day)</h3>
                <ul className="mt-2 space-y-1 text-sm text-gray-400">
                  {stats.storage.snapshots.map((s) => (
                    <li key={s.date}>{s.date}: {formatBytes(s.total_bytes)} · {s.users} users · {s.projects} projects</li>
                  ))}
                </ul>
                {stats.storage.note && <p className="mt-2 text-xs text-gray-500">{stats.storage.note}</p>}
              </>
            )}
            {stats.errors.length > 0 && (
              <p role="alert" className="mt-4 text-sm text-red-300">Some numbers could not be computed: {stats.errors.join('; ')}</p>
            )}
          </>
        )}
      </section>
    </AdminShell>
  );
}
