'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminFetchUsageReport, adminGrantMinutes, adminGrantUserTopup,
  type UsageReportRow,
} from '@/lib/api';

/** Admin — weekly usage + Extra-minutes grants. Limits are
 *  WEEKLY ONLY: the list below is one row per (user,
 *  billing-anchored week) from GET /api/admin/usage/report —
 *  minutes used, jobs run and top-up minutes used that week.
 *  There is no monthly balance anymore, and the old
 *  grant/adjust-credits endpoints are disabled server-side (they
 *  answer 422 when weekly-only limits are on), so this page never
 *  calls them. Extra minutes are granted two ways, both audited
 *  server-side: bonus minutes (promo / compensation, via
 *  POST /api/admin/users/{id}/grant-minutes) and top-up minutes
 *  (via POST /api/admin/users/{id}/topup, with a future expiry). */
export default function AdminCredits() {
  const [rows, setRows] = useState<UsageReportRow[]>([]);
  const [search, setSearch] = useState('');
  const [email, setEmail] = useState('');
  const [grantMinutes, setGrantMinutes] = useState('');
  const [grantSource, setGrantSource] = useState<'promo' | 'compensation'>('promo');
  const [grantExpiryDays, setGrantExpiryDays] = useState('');
  const [topupMinutes, setTopupMinutes] = useState('');
  const [topupExpiry, setTopupExpiry] = useState('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setRows(await adminFetchUsageReport());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load weekly usage.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function grantBonus() {
    setBusy(true); setError(''); setMessage('');
    try {
      const minutes = Number(grantMinutes) || 0;
      if (!email.trim()) throw new Error('Enter a user email.');
      if (minutes <= 0) throw new Error('Grant at least 1 minute.');
      if (!reason.trim()) throw new Error('A grant needs a reason.');
      const expiryDays = grantExpiryDays.trim() === '' ? undefined : Math.max(0, Math.floor(Number(grantExpiryDays)));
      await adminGrantMinutes(email.trim(), {
        minutes,
        source: grantSource,
        ...(expiryDays !== undefined ? { expiry_days: expiryDays } : {}),
        reason: reason.trim(),
      });
      setMessage(`Granted ${minutes} ${grantSource} minutes to ${email.trim()}${expiryDays !== undefined ? ` (expires in ${expiryDays} days)` : ''}. Bonus minutes are never refundable.`);
      setGrantMinutes(''); setReason('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Grant failed.');
    }
    setBusy(false);
  }

  async function grantTopup() {
    setBusy(true); setError(''); setMessage('');
    try {
      const minutes = Number(topupMinutes) || 0;
      if (!email.trim()) throw new Error('Enter a user email.');
      if (minutes <= 0) throw new Error('Grant at least 1 minute.');
      if (!topupExpiry) throw new Error('Pick an expiry date for the top-up minutes.');
      const expiresAt = Math.floor(new Date(`${topupExpiry}T23:59:59Z`).getTime() / 1000);
      if (!Number.isFinite(expiresAt) || expiresAt * 1000 <= Date.now()) throw new Error('Pick a future expiry date.');
      await adminGrantUserTopup(email.trim(), {
        minutes,
        expires_at: expiresAt,
        ...(reason.trim() ? { reason: reason.trim() } : {}),
      });
      setMessage(`Granted ${minutes} top-up minutes to ${email.trim()}, expiring ${topupExpiry}.`);
      setTopupMinutes(''); setTopupExpiry(''); setReason('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Grant failed.');
    }
    setBusy(false);
  }

  const q = search.trim().toLowerCase();
  const shown = q ? rows.filter((r) => r.user_id.toLowerCase().includes(q)) : rows;

  return (
    <AdminShell active="credits" title="Weekly usage & Extra minutes" description="Per-user weekly processing-minute usage, plus Extra-minutes grants.">
      <p className="mt-2 text-[var(--ss-muted)]">
        Usage limits are weekly only — each row is one user&apos;s billing-anchored week (7 days from their renewal date).
        Extra minutes (top-up, referral, promo and bonus) are granted below; every grant is written to the audit log.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="section-title">Weekly usage ({rows.length})</h2>
        <input id="credits-search" className="input mt-4" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by email" autoComplete="off" />
        {shown.length === 0 && <p className="mt-4 text-sm text-[var(--ss-muted)]">No weekly usage rows yet.</p>}
        {shown.length > 0 && (
          <table className="mt-4 w-full text-sm">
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
              {shown.map((r) => (
                <tr key={`${r.user_id}-${r.week_start}`} className="border-t border-[var(--ss-line)]">
                  <td className="py-2 pr-3">
                    <button type="button" className="font-semibold text-[var(--ss-accent-text)] hover:underline" onClick={() => setEmail(r.user_id)}>{r.user_id}</button>
                  </td>
                  <td className="py-2 pr-3">{r.week_start}</td>
                  <td className="py-2 pr-3 tabular-nums">{r.minutes_used}</td>
                  <td className="py-2 pr-3 tabular-nums">{r.jobs}</td>
                  <td className="py-2 tabular-nums">{r.topup_used}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card mt-6 p-5">
        <h2 className="section-title">Grant Extra minutes</h2>
        <p className="mt-2 text-sm text-[var(--ss-muted)]">Pick a user (click one in the table above, or type the email), then grant bonus minutes or top-up minutes. Both appear in the user&apos;s Extra minutes.</p>
        <label className="label mt-4" htmlFor="credits-email">User email</label>
        <input id="credits-email" className="input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="user@example.com" autoComplete="off" />
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <h3 className="font-semibold">Grant bonus minutes (promo / compensation)</h3>
            <label className="label mt-3" htmlFor="grant-minutes">Minutes</label>
            <input id="grant-minutes" className="input" type="number" min="0" value={grantMinutes} onChange={(e) => setGrantMinutes(e.target.value)} placeholder="0" />
            <label className="label mt-3" htmlFor="grant-source">Source</label>
            <select id="grant-source" className="input" value={grantSource} onChange={(e) => setGrantSource(e.target.value as 'promo' | 'compensation')}>
              <option value="promo">Promo</option>
              <option value="compensation">Compensation</option>
            </select>
            <label className="label mt-3" htmlFor="grant-expiry">Expires in (days, blank = server default)</label>
            <input id="grant-expiry" className="input" type="number" min="0" value={grantExpiryDays} onChange={(e) => setGrantExpiryDays(e.target.value)} placeholder="90" />
            <button id="credits-grant" className="btn-primary mt-4" onClick={grantBonus} disabled={busy}>Grant bonus minutes</button>
          </div>
          <div>
            <h3 className="font-semibold">Grant top-up minutes</h3>
            <label className="label mt-3" htmlFor="topup-minutes">Minutes</label>
            <input id="topup-minutes" className="input" type="number" min="0" value={topupMinutes} onChange={(e) => setTopupMinutes(e.target.value)} placeholder="0" />
            <label className="label mt-3" htmlFor="topup-expiry">Expires on</label>
            <input id="topup-expiry" className="input" type="date" value={topupExpiry} onChange={(e) => setTopupExpiry(e.target.value)} />
            <button id="credits-grant-topup" className="btn-primary mt-4" onClick={grantTopup} disabled={busy}>Grant top-up minutes</button>
          </div>
        </div>
        <label className="label mt-4" htmlFor="credits-reason">Reason (required for bonus minutes, written to the audit log)</label>
        <input id="credits-reason" className="input" type="text" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Goodwill top-up" autoComplete="off" />
      </section>
    </AdminShell>
  );
}
