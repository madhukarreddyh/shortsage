'use client';
import { useEffect, useMemo, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminAbuseFlagAction, adminFetchAbuseFlags, adminFetchSafetyEvents, adminFetchUsageReport,
  type AbuseFlag, type AbuseFlagAction, type SafetyEvent, type UsageReportRow,
} from '@/lib/api';

/** Admin — Safety and Abuse. Counts of fair-use limit hits by
 *  limit type, the users hitting limits most, the weekly usage
 *  report, and abuse flags with Review / Dismiss / Take action
 *  (warn, limit, suspend). Every number comes from the server;
 *  every action goes through the admin API (cookie session) and is
 *  audit-logged server-side. The numeric safety limits themselves
 *  live on the Plans page — this page never lists them. */
export default function AdminSafety() {
  const [events, setEvents] = useState<SafetyEvent[]>([]);
  const [flags, setFlags] = useState<AbuseFlag[]>([]);
  const [report, setReport] = useState<UsageReportRow[]>([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(true);
  const [limitFilter, setLimitFilter] = useState('');
  const [busyFlag, setBusyFlag] = useState('');
  const [actionNote, setActionNote] = useState<Record<string, string>>({});

  async function load() {
    setLoading(true); setError('');
    try {
      const [e, f, r] = await Promise.all([
        adminFetchSafetyEvents(),
        adminFetchAbuseFlags(),
        adminFetchUsageReport(),
      ]);
      setEvents(e); setFlags(f); setReport(r);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load safety data.');
    }
    setLoading(false);
  }

  useEffect(() => { load(); }, []);

  async function actOnFlag(flag: AbuseFlag, action: AbuseFlagAction) {
    setBusyFlag(flag.id); setError(''); setMessage('');
    try {
      await adminAbuseFlagAction(flag.id, action, actionNote[flag.id] ?? '');
      setMessage(`Flag for ${flag.user_id}: ${action}.`);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'That action failed.');
    }
    setBusyFlag('');
  }

  // Counts by limit type — the simple chart (bars sized to the
  // biggest count; no invented numbers, only server events).
  const byLimit = useMemo(() => {
    const counts = new Map<string, number>();
    for (const ev of events) counts.set(ev.limit_key, (counts.get(ev.limit_key) ?? 0) + 1);
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  }, [events]);
  const maxCount = byLimit.length > 0 ? byLimit[0][1] : 0;

  // Top users hitting limits.
  const byUser = useMemo(() => {
    const counts = new Map<string, number>();
    for (const ev of events) counts.set(ev.user_id, (counts.get(ev.user_id) ?? 0) + 1);
    return [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 10);
  }, [events]);

  const shownEvents = limitFilter ? events.filter((e) => e.limit_key === limitFilter) : events;
  const openFlags = flags.filter((f) => f.status !== 'dismissed');

  return (
    <AdminShell active="safety" title="Safety and Abuse" description="Fair-use limit hits, usage, and abuse flags — all from the server.">
      <p className="mt-2 text-[var(--ss-muted)]">
        When a fair-use limit blocks someone, the event lands here. The limits themselves are set on the Plans page and are never
        shown to users. Abuse flags come from the server&apos;s abuse detection.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}
      {loading && <p className="mt-6 text-sm text-[var(--ss-muted)]">Loading…</p>}

      {!loading && (
        <>
          <section className="card mt-6 p-5">
            <h2 className="section-title">Limit hits by type</h2>
            {byLimit.length === 0 && <p className="mt-3 text-sm text-[var(--ss-muted)]">No limit has blocked anyone yet.</p>}
            <ul className="mt-4 space-y-3">
              {byLimit.map(([key, count]) => (
                <li key={key}>
                  <button type="button" className="flex w-full flex-wrap items-center gap-3 text-left" onClick={() => setLimitFilter(limitFilter === key ? '' : key)} title="Tap to filter the events below">
                    <span className="w-44 shrink-0 truncate text-sm font-semibold">{key}</span>
                    <span className="h-2 min-w-0 flex-1 overflow-hidden rounded-lg bg-[var(--ss-line)]">
                      <span className="block h-full rounded-lg bg-[var(--ss-accent)]" style={{ width: `${maxCount > 0 ? (count / maxCount) * 100 : 0}%` }} />
                    </span>
                    <span className="w-10 shrink-0 text-right text-sm tabular-nums">{count}</span>
                  </button>
                </li>
              ))}
            </ul>
            {limitFilter && (
              <p className="mt-3 text-sm text-[var(--ss-muted)]">
                Showing only {limitFilter} events. <button type="button" className="font-semibold text-brand underline" onClick={() => setLimitFilter('')}>Show all</button>
              </p>
            )}
          </section>

          <section className="card mt-6 p-5">
            <h2 className="section-title">Top users hitting limits</h2>
            {byUser.length === 0 && <p className="mt-3 text-sm text-[var(--ss-muted)]">Nobody has hit a limit yet.</p>}
            <ul className="mt-4 space-y-2 text-sm">
              {byUser.map(([userId, count]) => (
                <li key={userId} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--ss-line)] p-3">
                  <span className="font-semibold">{userId}</span>
                  <span className="text-[var(--ss-muted)]">{count} hit{count === 1 ? '' : 's'}</span>
                </li>
              ))}
            </ul>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="section-title">Recent safety events ({shownEvents.length})</h2>
            {shownEvents.length === 0 && <p className="mt-3 text-sm text-[var(--ss-muted)]">No events yet.</p>}
            <ul className="mt-4 space-y-2 text-sm">
              {shownEvents.slice(0, 50).map((ev) => (
                <li key={ev.id} className="rounded-lg border border-[var(--ss-line)] p-3">
                  <span className="font-semibold">{ev.limit_key}</span>
                  {' · '}
                  <span className="text-[var(--ss-muted)]">
                    {ev.user_id} · tried {ev.attempted_value ?? '—'} (limit {ev.limit_value ?? '—'})
                    {' · '}{new Date(ev.created_at).toLocaleString()}
                  </span>
                </li>
              ))}
            </ul>
          </section>

          <section className="card mt-6 p-5">
            <h2 className="section-title">Usage report</h2>
            <p className="mt-1 text-sm text-[var(--ss-muted)]">Processing minutes used per user per billing-anchored week.</p>
            {report.length === 0 && <p className="mt-3 text-sm text-[var(--ss-muted)]">No usage rows yet.</p>}
            {report.length > 0 && (
              <div className="mt-4 overflow-x-auto">
                <table className="w-full min-w-[480px] text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase tracking-wide text-[var(--ss-faint)]">
                      <th className="py-2 pr-3">User</th>
                      <th className="py-2 pr-3">Week starting</th>
                      <th className="py-2 pr-3">Minutes used</th>
                      <th className="py-2 pr-3">Jobs</th>
                      <th className="py-2">Top-up used</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.slice(0, 50).map((row, i) => (
                      <tr key={`${row.user_id}-${row.week_start}-${i}`} className="border-t border-[var(--ss-line)]">
                        <td className="py-2 pr-3 font-semibold">{row.user_id}</td>
                        <td className="py-2 pr-3">{row.week_start}</td>
                        <td className="py-2 pr-3 tabular-nums">{row.minutes_used}</td>
                        <td className="py-2 pr-3 tabular-nums">{row.jobs}</td>
                        <td className="py-2 tabular-nums">{row.topup_used}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card mt-6 p-5">
            <h2 className="section-title">Abuse flags ({openFlags.length} open)</h2>
            {flags.length === 0 && <p className="mt-3 text-sm text-[var(--ss-muted)]">No abuse flags.</p>}
            <ul className="mt-4 space-y-3">
              {flags.map((flag) => (
                <li key={flag.id} className="rounded-lg border border-[var(--ss-line)] p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold">{flag.user_id}</span>
                    <span className={`rounded-lg px-3 py-1 text-xs ${flag.status === 'dismissed' ? 'bg-[var(--ss-raised)] text-[var(--ss-muted)]' : 'bg-amber-500/15 text-amber-300'}`}>{flag.status}</span>
                  </div>
                  <p className="mt-1 text-sm text-[var(--ss-muted)]">{flag.reason}{flag.details ? ` — ${flag.details}` : ''}</p>
                  <p className="mt-1 text-xs text-[var(--ss-faint)]">{new Date(flag.created_at).toLocaleString()}</p>
                  {flag.status !== 'dismissed' && (
                    <div className="mt-3">
                      <label className="label" htmlFor={`note-${flag.id}`}>Note (saved with the action)</label>
                      <input
                        id={`note-${flag.id}`}
                        className="input"
                        value={actionNote[flag.id] ?? ''}
                        onChange={(e) => setActionNote((n) => ({ ...n, [flag.id]: e.target.value }))}
                        placeholder="Optional note for the audit log"
                      />
                      <div className="mt-3 flex flex-wrap gap-2">
                        <button type="button" className="btn-outline px-3 py-1.5 text-sm" disabled={busyFlag === flag.id} onClick={() => actOnFlag(flag, 'review')}>Review</button>
                        <button type="button" className="btn-outline px-3 py-1.5 text-sm" disabled={busyFlag === flag.id} onClick={() => actOnFlag(flag, 'dismiss')}>Dismiss</button>
                        <button type="button" className="btn-outline px-3 py-1.5 text-sm" disabled={busyFlag === flag.id} onClick={() => actOnFlag(flag, 'warn')}>Warn user</button>
                        <button type="button" className="btn-outline px-3 py-1.5 text-sm" disabled={busyFlag === flag.id} onClick={() => actOnFlag(flag, 'limit')}>Limit account</button>
                        <button type="button" className="rounded-lg border border-red-500/40 px-3 py-1.5 text-sm text-red-300 hover:bg-red-500/10 disabled:opacity-50" disabled={busyFlag === flag.id} onClick={() => actOnFlag(flag, 'suspend')}>Suspend account</button>
                      </div>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </AdminShell>
  );
}
