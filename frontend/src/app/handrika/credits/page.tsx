'use client';
import { useEffect, useState } from 'react';
import AdminShell from '@/components/AdminShell';
import {
  adminListCredits, adminGetCredits, adminGrantCredits, adminAdjustCredits,
  getAdminSession, type CreditBalance,
} from '@/lib/api';

/** Admin — user credit balances. Balances come from the server-side
 *  ledger. Grant adds minutes/clips that never reset at the monthly
 *  boundary; Adjust changes only the granted bucket (plan quota is
 *  never touched, and a balance never goes below zero — the server
 *  enforces both). Both actions are audit-logged server-side. */
export default function AdminCredits() {
  const [balances, setBalances] = useState<CreditBalance[]>([]);
  const [search, setSearch] = useState('');
  const [detail, setDetail] = useState<{ balance: CreditBalance; ledger: { ts: number; kind: string; minutes: number; clips: number; reason: string }[] } | null>(null);
  const [email, setEmail] = useState('');
  const [grantMinutes, setGrantMinutes] = useState('');
  const [grantClips, setGrantClips] = useState('');
  const [adjustMinutes, setAdjustMinutes] = useState('');
  const [adjustClips, setAdjustClips] = useState('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      setBalances(await adminListCredits(session.token));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load credit balances.');
    }
  }

  useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  async function showDetail(userEmail: string) {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const d = await adminGetCredits(session.token, userEmail);
      setDetail(d);
      setEmail(userEmail);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load that user.');
    }
    setBusy(false);
  }

  async function grant() {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const minutes = Number(grantMinutes) || 0;
      const clips = Number(grantClips) || 0;
      if (!email.trim()) throw new Error('Enter a user email.');
      if (minutes <= 0 && clips <= 0) throw new Error('Grant at least some minutes or clips.');
      await adminGrantCredits(session.token, { email: email.trim(), minutes, clips, reason: reason.trim() || undefined });
      setMessage(`Granted ${minutes} min / ${clips} clips to ${email.trim()}.`);
      setGrantMinutes(''); setGrantClips(''); setReason('');
      await load();
      await showDetail(email.trim());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Grant failed.');
    }
    setBusy(false);
  }

  async function adjust() {
    setBusy(true); setError(''); setMessage('');
    try {
      const session = getAdminSession();
      if (!session) throw new Error('Sign in as admin first — go to /handrika/login.');
      const minutesDelta = Number(adjustMinutes) || 0;
      const clipsDelta = Number(adjustClips) || 0;
      if (!email.trim()) throw new Error('Enter a user email.');
      if (minutesDelta === 0 && clipsDelta === 0) throw new Error('Enter a non-zero change.');
      await adminAdjustCredits(session.token, { email: email.trim(), minutes_delta: minutesDelta, clips_delta: clipsDelta, reason: reason.trim() || undefined });
      setMessage(`Adjusted ${email.trim()} by ${minutesDelta} min / ${clipsDelta} clips.`);
      setAdjustMinutes(''); setAdjustClips(''); setReason('');
      await load();
      await showDetail(email.trim());
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Adjust failed.');
    }
    setBusy(false);
  }

  const q = search.trim().toLowerCase();
  const shown = q ? balances.filter((b) => b.email.toLowerCase().includes(q) || b.plan_name.toLowerCase().includes(q)) : balances;

  return (
    <AdminShell active="credits" title="User credits" description="Server-side credit ledger — minutes and clips per user.">
      <p className="mt-2 text-gray-400">
        Balances come from the server-side ledger. Granting adds minutes and clips that never reset at the monthly boundary. Adjusting changes only the granted top-up bucket — plan quota is never touched, and a balance never goes below zero. Both actions are written to the audit log.
      </p>

      {error && <p role="alert" className="mt-6 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300">{error}</p>}
      {message && <p role="status" className="mt-6 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-300">{message}</p>}

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">All balances ({balances.length})</h2>
        <input id="credits-search" className="input mt-4" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search by email or plan" autoComplete="off" />
        {shown.length === 0 && <p className="mt-4 text-sm text-gray-400">No users yet.</p>}
        {shown.length > 0 && (
          <table className="mt-4 w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase tracking-wide text-gray-500">
                <th className="py-2 pr-3">User</th>
                <th className="py-2 pr-3">Plan</th>
                <th className="py-2 pr-3">Minutes left</th>
                <th className="py-2 pr-3">Clips left</th>
                <th className="py-2">Granted</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((b) => (
                <tr key={b.email} className="border-t border-[#262B3D]">
                  <td className="py-2 pr-3">
                    <button type="button" className="font-semibold text-[#A78BFA] hover:underline" onClick={() => showDetail(b.email)}>{b.email}</button>
                  </td>
                  <td className="py-2 pr-3">{b.plan_name}</td>
                  <td className="py-2 pr-3 tabular-nums">{Math.floor(b.minutes_remaining)} / {Math.floor(b.minutes_total)}</td>
                  <td className="py-2 pr-3 tabular-nums">{b.clips_remaining} / {b.clips_total}</td>
                  <td className="py-2 tabular-nums">{Math.floor(b.granted_minutes)} min · {b.granted_clips} clips</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {detail && (
        <section className="card mt-6 p-5">
          <h2 className="text-xl font-bold">Ledger — {detail.balance.email}</h2>
          <p className="mt-2 text-sm text-gray-400">
            {detail.balance.plan_name} · {Math.floor(detail.balance.minutes_remaining)} min left of {Math.floor(detail.balance.minutes_total)} · {detail.balance.clips_remaining} clips left of {detail.balance.clips_total} · period {detail.balance.period}
          </p>
          {detail.ledger.length === 0 && <p className="mt-4 text-sm text-gray-400">No ledger entries yet.</p>}
          {detail.ledger.length > 0 && (
            <table className="mt-4 w-full text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wide text-gray-500">
                  <th className="py-2 pr-3">When</th>
                  <th className="py-2 pr-3">Kind</th>
                  <th className="py-2 pr-3">Minutes</th>
                  <th className="py-2 pr-3">Clips</th>
                  <th className="py-2">Reason</th>
                </tr>
              </thead>
              <tbody>
                {detail.ledger.slice().reverse().map((e, i) => (
                  <tr key={i} className="border-t border-[#262B3D]">
                    <td className="py-2 pr-3">{new Date(e.ts * 1000).toLocaleString()}</td>
                    <td className="py-2 pr-3">{e.kind}</td>
                    <td className="py-2 pr-3 tabular-nums">{e.minutes}</td>
                    <td className="py-2 pr-3 tabular-nums">{e.clips}</td>
                    <td className="py-2">{e.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      )}

      <section className="card mt-6 p-5">
        <h2 className="text-xl font-bold">Grant / adjust credits</h2>
        <p className="mt-2 text-sm text-gray-400">Pick a user (click one in the table above, or type the email), then grant new credits or adjust the granted bucket up or down.</p>
        <label className="label mt-4" htmlFor="credits-email">User email</label>
        <input id="credits-email" className="input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="user@example.com" autoComplete="off" />
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div>
            <h3 className="font-semibold">Grant (top-up, never resets)</h3>
            <label className="label mt-3" htmlFor="grant-minutes">Minutes</label>
            <input id="grant-minutes" className="input" type="number" min="0" value={grantMinutes} onChange={(e) => setGrantMinutes(e.target.value)} placeholder="0" />
            <label className="label mt-3" htmlFor="grant-clips">Clips</label>
            <input id="grant-clips" className="input" type="number" min="0" value={grantClips} onChange={(e) => setGrantClips(e.target.value)} placeholder="0" />
            <button id="credits-grant" className="btn-primary mt-4" onClick={grant} disabled={busy}>Grant credits</button>
          </div>
          <div>
            <h3 className="font-semibold">Adjust granted bucket (can be negative)</h3>
            <label className="label mt-3" htmlFor="adjust-minutes">Minutes change</label>
            <input id="adjust-minutes" className="input" type="number" value={adjustMinutes} onChange={(e) => setAdjustMinutes(e.target.value)} placeholder="0" />
            <label className="label mt-3" htmlFor="adjust-clips">Clips change</label>
            <input id="adjust-clips" className="input" type="number" value={adjustClips} onChange={(e) => setAdjustClips(e.target.value)} placeholder="0" />
            <button id="credits-adjust" className="btn-primary mt-4" onClick={adjust} disabled={busy}>Adjust credits</button>
          </div>
        </div>
        <label className="label mt-4" htmlFor="credits-reason">Reason (written to the audit log)</label>
        <input id="credits-reason" className="input" type="text" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Goodwill top-up" autoComplete="off" />
      </section>
    </AdminShell>
  );
}
